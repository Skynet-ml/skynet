"""Tests for the skills and plugins of the Linux system in which the engine runs, with a stand-in for that system."""

from __future__ import annotations

import json
import shlex
import time
from pathlib import Path
from typing import IO

import pytest

from ...config import settings
from .. import installed_plugins, installed_skills, plugin_directory, wsl_engine, wsl_home
from .fake_wsl import PRELOAD
from .plugin_home import SKILL, PluginHome, make_linux_home, read, write


@pytest.fixture
def linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Give the home folder of the stand-in Linux system.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The home folder there.
    """
    return make_linux_home(tmp_path, monkeypatch)


def _skill(root: Path, name: str = "tidy") -> Path:
    """Write one skill.

    Args:
        root: The skills folder.
        name: The skill's name.

    Returns:
        Its file.
    """
    return write(root / name / "SKILL.md", SKILL.format(name=name))


def _skills() -> dict[str, installed_skills.InstalledSkill]:
    """List the skills by name."""
    return {entry.skill.name: entry for entry in installed_skills.installed_skills()}


def _trash(linux: PluginHome) -> list[str]:
    """List the names in the trash of the Linux system, without their random ends."""
    return sorted(path.name.rpartition("-")[0] for path in (linux.home / ".skynet" / "trash").glob("*"))


def test_the_lists_show_the_linux_files_only(linux: PluginHome) -> None:
    """A skill and a plugin of Windows are in no list, and no path of the copy reaches the page."""
    _skill(linux.claude / "skills")
    linux.add_claude("acme", servers={"own": {"command": "${CLAUDE_PLUGIN_ROOT}/run"}})
    linux.add_codex("other", servers={"own": {"command": "run", "cwd": "sub"}})
    linux.add_antigravity("third")
    linux.add_marketplace([{"name": "offer"}])

    (skill,) = installed_skills.installed_skills()
    plugins = installed_plugins.installed_plugins()

    assert installed_skills.summary(skill)["path"] == "~/.claude/skills/tidy/SKILL.md"
    assert sorted(plugin.name for plugin in plugins) == ["acme", "other", "third"]
    shown = json.dumps([installed_plugins.summary(plugin) for plugin in plugins])
    assert "wsl-home-" not in shown
    servers = [server.raw for plugin in plugins for copy in plugin.copies for server in copy.servers]
    assert f"{linux.claude}/plugins/cache/tools/acme/1.0/run" in json.dumps(servers)
    assert f"{linux.codex}/plugins/cache/tools/other/1.0/sub" in json.dumps(servers)
    assert "wsl-home-" not in json.dumps(servers)
    assert list(plugin_directory.directory()) == ["offer"]


def test_a_silent_linux_system_gives_an_error_and_not_the_windows_files(linux: PluginHome, tmp_path: Path) -> None:
    """Nobody can take the files of Windows, or an empty list, for the files of the engine."""
    _skill(linux.claude / "skills")
    assert list(_skills()) == ["tidy"]
    (tmp_path / "linux" / "broken").touch()

    for read_list in (
        installed_skills.installed_skills,
        installed_plugins.installed_plugins,
        plugin_directory.directory,
    ):
        with pytest.raises(wsl_home.UnreachableError):
            read_list()


@pytest.mark.parametrize(
    "name", ["a b", "it's", "$(touch hacked)", "`touch hacked`", "-rf", "a;touch hacked", "תיקייה"]
)
def test_a_name_is_only_data(linux: PluginHome, name: str) -> None:
    """A folder's name runs nothing and is no option, in each of the steps."""
    file = _skill(linux.claude / "skills", name)
    (entry,) = installed_skills.installed_skills()

    installed_skills.set_enabled(entry, False)
    assert not file.exists()
    assert file.with_name("SKILL.md.off").is_file()
    (entry,) = installed_skills.installed_skills()
    assert not entry.enabled
    installed_skills.set_enabled(entry, True)
    assert file.is_file()
    installed_skills.delete_skill(_skills()[name])

    assert not file.parent.exists()
    assert _trash(linux) == [name]
    assert not list(linux.home.rglob("hacked"))
    assert not Path("hacked").exists()


def test_a_name_that_windows_cannot_write_is_left_out(linux: PluginHome) -> None:
    """A line end cannot add a line to the answer, and the other skills stay in the list."""
    for name in ("a\nD\t./b", "a:b", "nul", "dot."):
        _skill(linux.claude / "skills", name)
    _skill(linux.claude / "skills")

    assert list(_skills()) == ["tidy"]


def test_a_link_out_of_the_folder_is_not_copied(linux: PluginHome, tmp_path: Path) -> None:
    """A linked skill is in the list. A file in it that leads to a secret is not, and neither is a linked key."""
    secret = write(tmp_path / "secret.md", "secret")
    key = write(tmp_path / "id_rsa", "key")
    shared = _skill(tmp_path / "shared").parent
    (shared / "notes.md").symlink_to(secret)
    (linux.claude / "skills").mkdir(parents=True)
    (linux.claude / "skills" / "tidy").symlink_to(shared)
    _skill(linux.claude / "skills", "own").unlink()
    (linux.claude / "skills" / "own" / "SKILL.md").symlink_to(key)

    (entry,) = installed_skills.installed_skills()

    assert installed_skills.skill_files(entry) == ["SKILL.md"]
    texts = [path.read_bytes() for path in wsl_home._base().rglob("*") if path.is_file()]
    assert b"secret" not in texts
    assert b"key" not in texts


def test_a_delete_of_a_linked_skill_keeps_what_it_leads_to(linux: PluginHome, tmp_path: Path) -> None:
    """Only the link goes."""
    shared = _skill(tmp_path / "shared")
    (linux.claude / "skills").mkdir(parents=True)
    link = linux.claude / "skills" / "tidy"
    link.symlink_to(shared.parent)

    installed_skills.delete_skill(_skills()["tidy"])

    assert not link.is_symlink()
    assert shared.is_file()
    assert not _skills()


def test_a_command_behind_a_linked_folder_cannot_be_deleted(linux: PluginHome, tmp_path: Path) -> None:
    """Its real file is somewhere else."""
    file = write(tmp_path / "shared" / "fix.md", SKILL.format(name="fix"))
    (linux.claude / "commands").mkdir(parents=True)
    (linux.claude / "commands" / "team").symlink_to(file.parent)

    (entry,) = installed_skills.installed_skills()

    assert not entry.deletable
    with pytest.raises(PermissionError):
        installed_skills.delete_skill(entry)
    assert file.is_file()


def test_a_trash_that_is_a_link_stops_a_delete(linux: PluginHome, tmp_path: Path) -> None:
    """Nothing moves through the link."""
    file = _skill(linux.claude / "skills")
    (tmp_path / "elsewhere").mkdir()
    (linux.home / ".skynet" / "trash").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(OSError):
        installed_skills.delete_skill(_skills()["tidy"])

    assert file.is_file()
    assert not list((tmp_path / "elsewhere").iterdir())


def test_the_managed_skills_of_linux_cannot_change(linux: PluginHome, tmp_path: Path) -> None:
    """The organization's skills stay on."""
    _skill(tmp_path / "etc" / ".claude" / "skills")

    entry = _skills()["tidy"]

    assert not entry.editable
    assert not entry.deletable


def test_the_off_list_outlives_the_copy(linux: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each start has another copy, and another Linux system has a list of its own."""
    _skill(linux.claude / "skills")
    installed_skills.set_enabled(_skills()["tidy"], False)
    text = installed_skills._off_list().read_text()
    assert str(linux.claude / "skills/tidy/SKILL.md") in text
    assert "wsl-home-" not in text
    first = wsl_home._Copy.base

    monkeypatch.setattr(wsl_home._Copy, "base", None)

    assert not _skills()["tidy"].enabled
    assert wsl_home._Copy.base != first
    own = installed_skills._off_list()
    monkeypatch.setattr(settings, "engine_wsl_distro", "Debian")
    assert installed_skills._off_list() != own


def test_a_change_of_a_file_comes_and_the_rest_does_not_come_again(
    linux: PluginHome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the changed file travels, a deleted file goes, and a folder can take the place of a file."""
    file = _skill(linux.claude / "skills")
    _skill(linux.claude / "skills", "other")
    extra = write(file.parent / "extra", "one")
    _skills()
    put: list[str] = []
    real = wsl_home._put
    monkeypatch.setattr(wsl_home, "_put", lambda path, *rest: (put.append(path), real(path, *rest)))

    write(file, SKILL.format(name="tidy") + "More.\n")
    extra.unlink()
    write(extra / "deep.txt", "two")
    entry = _skills()["tidy"]

    assert put == [str(file), str(extra / "deep.txt")] or put == [str(extra / "deep.txt"), str(file)]
    assert "More." in entry.skill.body
    assert installed_skills.skill_files(entry) == ["SKILL.md", "extra/deep.txt"]
    (linux.claude / "skills" / "other" / "SKILL.md").unlink()
    assert list(_skills()) == ["tidy"]


def test_the_switch_of_a_plugin_runs_the_linux_cli(linux: PluginHome, tmp_path: Path) -> None:
    """Claude Code there changes its own settings, and Codex's file changes in place."""
    linux.add_claude("acme")
    linux.add_codex("acme")
    (linux.codex / "config.toml").chmod(0o640)

    plugin = installed_plugins.set_enabled("acme", False)

    assert plugin
    assert not plugin.enabled
    assert read(linux.claude / "settings.json") == {"enabledPlugins": {"acme@tools": False}}
    assert "enabled = false" in (linux.codex / "config.toml").read_text()
    assert (linux.codex / "config.toml").stat().st_mode & 0o777 == 0o640
    calls = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [(call[0], call[1][:2]) for call in calls] == [("claude", ["plugin", "disable"])]
    assert calls[0][2] == {"HOME": str(linux.home), "CLAUDE_CONFIG_DIR": None, "CODEX_HOME": None}


def test_an_install_and_an_uninstall_run_in_linux(linux: PluginHome) -> None:
    """The plugin comes and goes there, and Antigravity's folder goes to the trash there."""
    linux.add_marketplace([{"name": "offer"}])
    (offers,) = plugin_directory.directory().values()
    plugin_directory.install("offer", [offer.id for offer in offers])
    assert (linux.claude / "plugins/cache/tools/offer/1.0").is_dir()
    linux.add_antigravity("offer")

    assert installed_plugins.uninstall("offer") is None

    assert not read(linux.claude / "plugins/installed_plugins.json")["plugins"]
    assert _trash(linux) == ["offer"]


def test_a_settings_file_that_changed_in_the_meantime_stays(linux: PluginHome) -> None:
    """The text of the CLI wins, also over a new file."""
    file = write(linux.codex / "config.toml", "new = 1\n")
    wsl_home.view()

    for before in (b"old = 1\n", None):
        with pytest.raises(OSError):
            wsl_home.write(wsl_home.local(str(file)), before, "mine = 1\n")

    assert file.read_text() == "new = 1\n"
    assert [path.name for path in linux.codex.iterdir()] == ["config.toml"]


def test_a_linked_settings_file_stays_a_link(linux: PluginHome, tmp_path: Path) -> None:
    """A user who keeps settings in another folder keeps that."""
    real = write(tmp_path / "dotfiles" / "config.toml", "a = 1\n")
    linux.codex.mkdir()
    link = linux.codex / "config.toml"
    link.symlink_to(real)
    wsl_home.view()

    wsl_home.write(wsl_home.local(str(link)), b"a = 1\n", "a = '$(x)'\n")

    assert link.is_symlink()
    assert real.read_text() == "a = '$(x)'\n"


def test_an_install_path_that_looks_like_an_option_is_only_a_path(linux: PluginHome) -> None:
    """GNU ``tar`` runs the program of ``--checkpoint-action`` also when the option is in its list of names."""
    names: list[str] = []
    look = wsl_home._Look()
    path = "/--checkpoint-action=exec=sh"
    look.files[path] = "1 1"
    look.real[path] = path
    wsl_home.view()
    real = wsl_engine._run

    def run(script: str, seconds: float | None = None, into: IO[bytes] | None = None) -> bytes | None:
        """Note the names that the reader gets.

        Args:
            script: The script.
            seconds: Its time limit.
            into: The file for the answer.

        Returns:
            The real answer.
        """
        names.extend(line for line in script.splitlines() if "checkpoint" in line)
        return real(script, seconds, into)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(wsl_engine, "_run", run)
        wsl_home._fetch(look, [path])

    assert names == [path]
    assert not look.files


def _copied() -> bytes:
    """Return the content of each file in the copy."""
    return b"\n".join(path.read_bytes() for path in wsl_home._base().rglob("*") if path.is_file())


def test_a_line_end_in_a_name_cannot_turn_a_link_into_a_file(linux: PluginHome, tmp_path: Path) -> None:
    """A plugin repository chooses its names. None of them adds a line to the answer."""
    secret = write(tmp_path / "secret.md", "private text")
    plugin = linux.claude / "plugins/cache/tools/acme/1.0"
    linux.add_claude("acme")
    (plugin / "README.md").symlink_to(secret)
    write(plugin / "a\n123 17 ." / "README.md", "x")
    write(plugin / "a\nT\t" / "x", "x")
    write(plugin / "a\nR\tx" / "y", "x")
    write(plugin / "b\nL\tf\t." / "README.md", "x")
    (plugin / "c\nL\td\t.").symlink_to(tmp_path)

    assert [one.name for one in installed_plugins.installed_plugins()] == ["acme"]

    assert b"private text" not in _copied()
    assert not wsl_home.local(f"{plugin}/README.md").exists()


def test_a_tab_in_a_name_or_a_target_adds_no_field(linux: PluginHome, tmp_path: Path) -> None:
    """A link with such a name, and a link to such a folder, are left out."""
    skills = linux.claude / "skills"
    _skill(skills)
    for index, target in enumerate(("odd\tfolder", "odd\nfolder", "odd\n")):
        _skill(tmp_path / target, "inner")
        (skills / f"to-{index}").symlink_to(tmp_path / target / "inner")
    (skills / "own\tx\t1 1").symlink_to(tmp_path)
    (skills / "x\ty").mkdir()

    assert list(_skills()) == ["tidy"]


@pytest.mark.parametrize("swapped", ["SKILL.md", "sub/notes.md", "linked"])
def test_a_link_that_comes_between_the_look_and_the_read_gives_nothing(
    linux: PluginHome, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swapped: str
) -> None:
    """An agent can change a file, the folder above it, or the folder of a linked skill at any moment."""
    outside = tmp_path / "outside"
    for file in ("SKILL.md", "notes.md"):
        write(outside / file, "private text")
    skill = _skill(linux.claude / "skills").parent
    write(skill / "sub" / "notes.md", "own")
    shared = _skill(tmp_path / "shared", "linked").parent
    (linux.claude / "skills" / "linked").symlink_to(shared)
    place = {"SKILL.md": skill / "SKILL.md", "sub/notes.md": skill / "sub", "linked": shared}[swapped]
    real = wsl_engine._run

    def run(script: str, seconds: float | None = None, into: IO[bytes] | None = None) -> bytes | None:
        """Put the link there just before the files are read.

        Args:
            script: The script.
            seconds: Its time limit.
            into: The file for the answer.

        Returns:
            The real answer.
        """
        if str(skill / "SKILL.md") in script.splitlines() or f".{skill / 'SKILL.md'}" in script.splitlines():
            place.rename(tmp_path / "away")
            place.symlink_to(outside / "SKILL.md" if swapped == "SKILL.md" else outside)
        return real(script, seconds, into)

    monkeypatch.setattr(wsl_engine, "_run", run)
    wsl_home.view()

    assert place.is_symlink()
    assert b"private text" not in _copied()


def _plugin_skills(linux: PluginHome) -> dict[str, list[str]]:
    """List the skills of each plugin. The reader of a Mac or a Linux computer must show the same ones.

    Args:
        linux: The home folder there.

    Returns:
        The names by plugin.
    """
    shown, direct = (
        {
            plugin.name: sorted(skill.name for copy in plugin.copies for skill in copy.skills)
            for plugin in installed_plugins.installed_plugins(home=home, environ=environ)
        }
        for home, environ in ((None, None), (linux.home, {}))
    )
    assert shown == direct
    return shown


@pytest.mark.parametrize("add", ["add_claude", "add_codex", "add_antigravity"])
def test_a_linked_folder_inside_a_plugin_counts(linux: PluginHome, add: str) -> None:
    """Many repositories keep the skills in ``.agents/skills`` and link the other names to it."""
    plugin = getattr(linux, add)("acme")
    (plugin / ".agents").mkdir()
    (plugin / "skills").rename(plugin / ".agents" / "real")
    (plugin / ".agents" / "skills").symlink_to("real")
    (plugin / "skills").symlink_to(".agents/skills")

    assert [len(names) for names in _plugin_skills(linux).values()] == [1]


def test_a_linked_plugin_of_antigravity_counts(linux: PluginHome, tmp_path: Path) -> None:
    """A user links the folder in which the plugin is written. An uninstall removes only the link."""
    plugin = linux.fill(tmp_path / "work" / "mine", "plugin.json", name="mine")
    (plugin / "skills").rename(plugin / "real")
    (plugin / "skills").symlink_to("real")
    write(tmp_path / "private" / "notes.md", "private text")
    (linux.antigravity / "plugins").mkdir(parents=True)
    (linux.antigravity / "plugins" / "mine").symlink_to(plugin)
    (linux.antigravity / "plugins" / "other").symlink_to(tmp_path / "private")

    assert [(name, len(skills)) for name, skills in _plugin_skills(linux).items()] == [("mine", 1)]
    assert b"private text" not in _copied()

    installed_plugins.uninstall("mine")

    assert not (linux.antigravity / "plugins" / "mine").is_symlink()
    assert (plugin / "plugin.json").is_file()


def test_a_linked_folder_out_of_the_plugins_is_not_copied(linux: PluginHome, tmp_path: Path) -> None:
    """A plugin repository cannot bring a folder of the user into the lists."""
    _skill(tmp_path / "outside", "secret")
    plugin = linux.add_claude("acme")
    (plugin / "commands").symlink_to(tmp_path / "outside")
    (plugin / "inner").symlink_to(linux.home)
    (plugin / "skills" / "secret").symlink_to(tmp_path / "outside" / "secret")

    (found,) = installed_plugins.installed_plugins()

    assert [len(copy.skills) for copy in found.copies] == [1]
    assert b"Body of secret" not in _copied()


def test_links_in_a_circle_end(linux: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """A plugin repository cannot fill the disk with links that lead to each other."""
    monkeypatch.setattr(wsl_home, "_MAX_LINKED_ENTRIES", 200)
    plugin = linux.add_claude("acme")
    for one, other in (("a", "b"), ("b", "a")):
        (plugin / one).mkdir()
        write(plugin / one / "x.txt", one)
        for index in range(20):
            (plugin / one / f"to-{index}").symlink_to(f"../{other}")
            (plugin / one / f"up-{index}").symlink_to("..")

    (found,) = installed_plugins.installed_plugins()

    assert [len(copy.skills) for copy in found.copies] == [1]
    assert len(list(wsl_home._base().rglob("*"))) < 400


@pytest.mark.parametrize("once", [True, False])
def test_a_file_that_changes_during_the_read_does_not_fail_the_page(linux: PluginHome, once: bool) -> None:
    """Skynet reads it one more time. Then only its skill is left out, also when an older copy of it is here."""
    _skill(linux.claude / "skills", "calm")
    file = _skill(linux.claude / "skills", "busy")
    linux.add_claude("acme")
    assert set(_skills()) >= {"busy", "calm"}
    write(file, SKILL.format(name="busy") + "More.\n")
    change = f"""
      const file = {json.dumps(str(file))}, {{ fstatSync, openSync, existsSync, writeFileSync }} = fs;
      const mark = {json.dumps(str(linux.home / "mark"))}, opened = new Set();
      const open = fs.openSync;
      fs.openSync = (path, ...rest) => {{ const fd = open(path, ...rest); if (path === file) opened.add(fd); return fd; }};
      fs.fstatSync = (fd, ...rest) => {{
        const stat = fstatSync(fd, ...rest);
        if (opened.delete(fd) && !({json.dumps(once)} && existsSync(mark))) {{
          writeFileSync(mark, "");
          stat.size += 5;
        }}
        return stat;
      }};
    """
    with (Path(settings.engine_wsl_root) / PRELOAD).open("a") as preload:
        preload.write(f"{{{change}}}\n")

    names = set(_skills())

    assert "calm" in names
    assert ("busy" in names) is once
    assert [plugin.name for plugin in installed_plugins.installed_plugins()] == ["acme"]


def test_a_damaged_list_cannot_copy_a_whole_home_folder(linux: PluginHome) -> None:
    """An install path that is the root, the home folder or a folder above it is left out."""
    write(linux.home / "private.txt", "x")
    parents = ["/", str(linux.home), str(linux.home.parent), f"{linux.home}/../home"]
    plugins = {f"p{index}@m": [{"scope": "user", "installPath": path}] for index, path in enumerate(parents)}
    write(linux.claude / "plugins" / "installed_plugins.json", {"version": 2, "plugins": plugins})

    installed_plugins.installed_plugins()

    assert not list(wsl_home._base().rglob("private.txt"))


def test_a_command_that_hangs_ends(linux: PluginHome, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Linux system gets the time limit. This Mac has no ``timeout``, so a stand-in notes it."""
    stub = write(
        tmp_path / "bin" / "timeout", f'#!/bin/sh\necho "$*" > {shlex.quote(str(tmp_path / "limit"))}\nexit 124\n'
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", settings.engine_wsl_path)

    with pytest.raises(OSError):
        wsl_home.run(["sleep", "60"], 7)

    assert (tmp_path / "limit").read_text().startswith("-k 5 7 env -u CLAUDE_CONFIG_DIR")
    assert (tmp_path / "limit").read_text().endswith(" sleep 60\n")


def test_a_moved_cli_folder_counts_and_a_windows_variable_does_not(
    linux: PluginHome, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the folder that the user chose in Skynet moves the lists of the engine."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "windows" / ".claude"))
    _skill(tmp_path / "moved" / "skills", "moved")
    folders = {"CLAUDE_CONFIG_DIR": str(tmp_path / "moved")}
    monkeypatch.setattr(wsl_home.cli_settings, "folder_for", folders.get)

    assert list(_skills()) == ["moved"]


def test_the_waiting_requests_share_one_failure(linux: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """Several lists of one page do not wait for the time limit one after the other."""
    monkeypatch.setattr(wsl_home._Copy, "failed", time.monotonic() + 60)
    monkeypatch.setattr(wsl_engine, "_run", lambda *_: pytest.fail("It asked again."))

    with pytest.raises(wsl_home.UnreachableError):
        wsl_home.view()


def test_a_skill_opens_from_the_linux_system(linux: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows gets the real file and not the copy, and a link that now leads to a program does not open."""
    opened: list[str] = []
    monkeypatch.setattr(installed_skills, "_start_file", lambda path: opened.append(str(path)) is None)
    file = _skill(linux.claude / "skills")
    entry = _skills()["tidy"]

    assert installed_skills._open_in_wsl(entry, False)
    assert installed_skills._open_in_wsl(entry, True)
    file.unlink()
    file.symlink_to("/bin/sh")
    assert not installed_skills._open_in_wsl(entry, False)

    assert opened == [wsl_engine.windows_name(str(path)) for path in (file, file.parent)]
