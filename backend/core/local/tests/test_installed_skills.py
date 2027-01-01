"""Tests for the user's installed skills: the list, the switch, the delete, and the files the user can read."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from .. import installed_skills as skills
from .plugin_home import SKILL, PluginHome, make_plugin_home, write


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Give a fake home folder, a data folder and a trash that only moves things.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The fake home.
    """
    fake = make_plugin_home(tmp_path / "home", monkeypatch)
    trashed = tmp_path / "trashed"
    trashed.mkdir()

    def trash(paths: list[Path]) -> None:
        """Move things to the fake trash.

        Args:
            paths: The things.
        """
        for path in paths:
            path.rename(trashed / f"{len(list(trashed.iterdir()))}-{path.name}")

    monkeypatch.setattr(skills, "move_to_trash", trash)
    monkeypatch.setattr(skills.settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(skills, "_KEPT", {})
    return fake


def _skill(root: Path, name: str = "tidy") -> Path:
    """Write one skill.

    Args:
        root: The skills folder.
        name: The skill's name.

    Returns:
        Its file.
    """
    return write(root / name / "SKILL.md", SKILL.format(name=name))


def _only() -> skills.InstalledSkill:
    """Return the only skill of the list."""
    (entry,) = skills.installed_skills()
    return entry


def test_one_skill_in_two_clis_is_one_row(fake: PluginHome) -> None:
    """The same text is one skill; another text with the same name is another."""
    _skill(fake.claude / "skills")
    _skill(fake.codex / "skills")
    for folder in (".cursor", ".grok"):
        write(fake.home / folder / "skills/tidy/SKILL.md", SKILL.format(name="tidy") + "More.\n")

    first, second = skills.installed_skills()

    assert skills.summary(first)["sources"] == [
        {"slug": "claude-code", "name": "Claude Code"},
        {"slug": "codex-cli", "name": "Codex"},
    ]
    assert skills.summary(first)["path"] == "~/.claude/skills/tidy/SKILL.md"
    assert second.sources == [("acp:cursor", "Grok Build")]


def test_a_skill_goes_off_and_on_in_every_cli(fake: PluginHome) -> None:
    """The file gets its .off name, the row stays, and the switch brings the file back."""
    files = [_skill(fake.claude / "skills"), _skill(fake.codex / "skills")]
    skill_id = _only().id

    skills.set_enabled(_only(), False)
    assert [file.exists() for file in files] == [False, False]
    off = _only()
    assert (off.enabled, off.id, len(off.copies)) == (False, skill_id, 2)

    skills.set_enabled(off, True)
    assert [file.exists() for file in files] == [True, True]
    assert _only().enabled


def test_a_copy_with_its_own_text_stays_off(fake: PluginHome) -> None:
    """A copy that the user edits while it is off is another skill, and the switch of one leaves the other."""
    files = [_skill(fake.claude / "skills"), _skill(fake.codex / "skills")]
    skills.set_enabled(_only(), False)
    with files[0].with_name("SKILL.md.off").open("a", encoding="utf-8") as file:
        file.write("more\n")
    edited, other = sorted(skills.installed_skills(), key=lambda entry: entry.copies[0].cli)

    skills.set_enabled(edited, True)

    assert [file.exists() for file in files] == [True, False]
    assert {entry.id: entry.enabled for entry in skills.installed_skills()} == {edited.id: True, other.id: False}


def test_a_switch_that_fails_changes_nothing(fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """The files that were renamed first get their names back."""
    files = [_skill(fake.claude / "skills"), _skill(fake.codex / "skills")]

    def full(records: object) -> None:
        """Fail as a full disk does.

        Args:
            records: Not used.

        Raises:
            OSError: Always.
        """
        raise OSError("disk")

    entry = _only()
    monkeypatch.setattr(skills, "_save_off_records", full)
    with pytest.raises(OSError):
        skills.set_enabled(entry, False)
    assert [file.exists() for file in files] == [True, True]


def test_one_undo_that_fails_does_not_stop_the_others(fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file that cannot get its name back leaves the undo of the other files alone."""
    files = [_skill(fake.claude / "skills"), _skill(fake.codex / "skills")]
    entry = _only()
    stuck = entry.copies[-1].path
    rename = Path.rename

    def locked(path: Path, target: Path) -> Path:
        """Refuse to give one file its name back.

        Args:
            path: The file.
            target: Its new name.

        Returns:
            The new path.

        Raises:
            OSError: The target is the stuck file.
        """
        if target == stuck:
            raise OSError("locked")
        return rename(path, target)

    def full(records: object) -> None:
        """Fail as a full disk does.

        Args:
            records: Not used.

        Raises:
            OSError: Always.
        """
        raise OSError("disk")

    monkeypatch.setattr(Path, "rename", locked)
    monkeypatch.setattr(skills, "_save_off_records", full)
    with pytest.raises(OSError, match="disk"):
        skills.set_enabled(entry, False)
    assert [file for file in files if not file.exists()] == [stuck]


def test_an_old_off_file_goes_to_the_trash(fake: PluginHome, tmp_path: Path) -> None:
    """The switch never writes over a file of the user."""
    file = _skill(fake.claude / "skills")
    file.with_name("SKILL.md.off").write_text("old", encoding="utf-8")

    skills.set_enabled(_only(), False)

    assert [path.read_text(encoding="utf-8") for path in (tmp_path / "trashed").iterdir()] == ["old"]


def test_a_delete_moves_the_skill_to_the_trash(fake: PluginHome, tmp_path: Path) -> None:
    """The real folder goes to the trash once, a link to it goes, and other skills stay."""
    folder = _skill(fake.home / ".agents" / "skills").parent
    (fake.claude / "skills").mkdir(parents=True)
    (fake.claude / "skills" / "tidy").symlink_to(folder)
    other = _skill(fake.claude / "skills", "other")

    skills.delete_skill(next(entry for entry in skills.installed_skills() if entry.skill.name == "tidy"))

    assert not os.path.lexists(folder)
    assert not os.path.lexists(fake.claude / "skills" / "tidy")
    assert other.is_file()
    assert (tmp_path / "trashed" / "0-tidy" / "SKILL.md").is_file()


def test_a_delete_of_a_link_keeps_the_skill_it_points_to(fake: PluginHome, tmp_path: Path) -> None:
    """The user's own work folder is not Skynet's to delete."""
    work = _skill(tmp_path / "work").parent
    (fake.claude / "skills").mkdir(parents=True)
    (fake.claude / "skills" / "tidy").symlink_to(work)

    skills.delete_skill(_only())

    assert skills.installed_skills() == []
    assert (work / "SKILL.md").is_file()
    assert list((tmp_path / "trashed").iterdir()) == []


def test_a_command_behind_a_linked_folder_cannot_be_deleted(fake: PluginHome, tmp_path: Path) -> None:
    """The real file is in a folder that Skynet does not own."""
    real = write(tmp_path / "work" / "ship.md", "Ship it.\n")
    (fake.claude / "commands").mkdir(parents=True)
    (fake.claude / "commands" / "team").symlink_to(real.parent)

    entries = skills.installed_skills()
    assert entries, "the command is in the list"
    assert not entries[0].deletable
    with pytest.raises(PermissionError):
        skills.delete_skill(entries[0])
    assert real.is_file()


@pytest.mark.parametrize("place", ["work/tidy", "home/.claude/commands/../../../work/tidy"])
def test_the_off_list_cannot_name_a_file_outside_the_skill_folders(
    fake: PluginHome, tmp_path: Path, place: str
) -> None:
    """A damaged list neither shows a file of another folder nor lets a delete reach it."""
    (fake.claude / "skills").mkdir(parents=True)
    (fake.claude / "commands").mkdir()
    write(tmp_path / "work" / "tidy" / "SKILL.md.off", SKILL.format(name="tidy"))
    path = str(tmp_path / place / "SKILL.md")
    row = {"name": "tidy", "copies": [{"slug": "claude-code", "cli": "Claude Code", "path": path}]}
    write(tmp_path / "state" / "skills-off.json", [row, 3, {"name": "x"}, {"name": "x", "copies": [{}]}])

    assert skills.installed_skills() == []


def test_a_plugin_skill_is_only_to_read(fake: PluginHome) -> None:
    """The user can open a plugin's skill, but its plugin owns its switch and its files."""
    file = fake.add_claude() / "skills" / "tidy" / "SKILL.md"
    assert skills.installed_skills() == []
    (entry,) = skills._plugin_skills()

    found = skills.find_skill(entry.id)
    assert found is not None
    assert (found.editable, found.deletable) == (False, False)
    with pytest.raises(PermissionError):
        skills.set_enabled(found, False)
    with pytest.raises(PermissionError):
        skills.delete_skill(found)
    assert file.is_file()


def test_only_the_files_of_the_skill_can_be_read(fake: PluginHome, tmp_path: Path) -> None:
    """A path with dots, a hidden file and a link out of the folder give nothing."""
    folder = _skill(fake.claude / "skills").parent
    write(folder / "docs" / "more.md", "more")
    write(folder / ".env", "KEY=1")
    write(folder / "node_modules" / "x.js", "x")
    (folder / "image.bin").write_bytes(b"\x00\x01")
    outside = write(tmp_path / "key.txt", "private")
    (folder / "link.txt").symlink_to(outside)
    (folder / "linked").symlink_to(tmp_path)
    entry = _only()

    assert skills.skill_files(entry) == ["SKILL.md", "image.bin", "docs/more.md"]
    assert skills.read_skill_file(entry, "docs/more.md") == "more"
    assert skills.read_skill_file(entry, "SKILL.md") == "Body of tidy.\n"
    raw = skills.read_skill_file(entry, "SKILL.md", raw=True)
    assert raw is not None
    assert raw.startswith("---\nname: tidy")
    for file in ("link.txt", "linked/key.txt", "../../../../key.txt", str(outside), ".env", "image.bin"):
        assert skills.read_skill_file(entry, file) is None, file


def test_a_skill_file_that_links_to_another_type_is_not_read(fake: PluginHome, tmp_path: Path) -> None:
    """A SKILL.md that is a link to a key or a program is never shown raw or opened."""
    key = write(tmp_path / "id_key", SKILL.format(name="tidy"))
    folder = fake.claude / "skills" / "tidy"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").symlink_to(key)

    assert skills.read_skill_file(_only(), "SKILL.md", raw=True) is None


def test_a_kept_skill_is_read_again_after_a_change(fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """The requests of one opened skill share one look at the folders."""
    file = _skill(fake.claude / "skills")
    skill_id = _only().id
    looks: list[int] = []
    look = skills.installed_skills

    def counted() -> list[skills.InstalledSkill]:
        """Count each look.

        Returns:
            The skills.
        """
        looks.append(1)
        return look()

    monkeypatch.setattr(skills, "installed_skills", counted)
    assert skills.kept_skill(skill_id) is skills.kept_skill(skill_id)
    assert len(looks) == 1
    os.utime(file, ns=(1, 1))
    assert skills.kept_skill(skill_id) is not None
    assert len(looks) == 2
    file.unlink()
    assert skills.kept_skill(skill_id) is None


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("system", ["mac", "windows", "linux"])
async def test_open_per_system(
    fake: PluginHome, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, enabled: bool
) -> None:
    """Each system opens the text or its folder; Linux and a link to a program open nothing."""
    file = _skill(fake.claude / "skills").resolve()
    if not enabled:
        skills.set_enabled(_only(), False)
    entry = _only()
    calls: list[tuple[str, ...]] = []

    async def run(*args: str) -> bool:
        """Stand in for the Mac's command.

        Args:
            args: Its arguments.

        Returns:
            True.
        """
        calls.append(args)
        return True

    monkeypatch.setattr(skills, "_run_open", run)
    monkeypatch.setattr(skills, "_start_file", lambda path: bool([calls.append((str(path),))]))
    monkeypatch.setattr(skills, "IS_WINDOWS", system == "windows")
    monkeypatch.setattr(skills, "CAN_OPEN", system != "linux")

    opened = [await skills.open_skill(entry, reveal=False), await skills.open_skill(entry, reveal=True)]

    now, folder = str(entry.file.resolve()), str(file.parent)
    expected = {
        "mac": [(now,) if enabled else ("-t", now), ("-R", str(entry.file))],
        "windows": [(now,) if enabled else (folder,), (folder,)],
        "linux": [],
    }
    assert opened == [system != "linux"] * 2
    assert calls == expected[system]

    calls.clear()
    program = write(tmp_path / "run.command", "x")
    entry.file.unlink()
    entry.file.symlink_to(program)
    assert not await skills.open_skill(entry, reveal=False)
    assert calls == []


def test_the_list_of_off_skills_forgets_what_is_gone(fake: PluginHome, tmp_path: Path) -> None:
    """A skill that is off can be deleted, and its record goes too."""
    _skill(fake.claude / "skills")
    skills.set_enabled(_only(), False)

    skills.delete_skill(_only())

    assert skills.installed_skills() == []
    assert json.loads((tmp_path / "state" / "skills-off.json").read_text(encoding="utf-8")) == []


def test_a_skill_on_a_disk_that_is_away_stays_off(fake: PluginHome, tmp_path: Path) -> None:
    """A change of another skill does not forget it, so it can go on again when its disk is back."""
    disk = tmp_path / "disk"
    _skill(disk)
    folder = fake.claude / "skills"
    folder.mkdir(parents=True)
    (folder / "tidy").symlink_to(disk / "tidy", target_is_directory=True)
    skills.set_enabled(_only(), False)
    _skill(folder, "other")

    disk.rename(tmp_path / "away")
    skills.set_enabled(_only(), False)
    (tmp_path / "away").rename(disk)

    assert {entry.skill.name: entry.enabled for entry in skills.installed_skills()} == {"other": False, "tidy": False}


@pytest.mark.parametrize(
    ("provider", "names"),
    [
        ("codex-cli", {"codex", "agents", "in-agents"}),
        ("opencode", {"claude", "agents", "in-agents", "in-claude"}),
        ("copilot", {"agents", "in-agents", "in-claude"}),
        ("acp:factory-droid", {"agents", "in-agents"}),
        ("pi", {"pi"}),
        ("acp:unknown", set()),
    ],
)
def test_a_clis_own_skills_are_known(tmp_path: Path, provider: str, names: set[str]) -> None:
    """Each CLI's own folders count, in the home folder and in the project; the skills of others do not."""
    home, project = tmp_path / "home", tmp_path / "home/project"
    for folder, name in (
        (home / ".codex/skills", "codex"),
        (home / ".claude/skills", "claude"),
        (home / ".agents/skills", "agents"),
        (home / ".pi/agent/skills", "pi"),
        (project / ".agents/skills", "in-agents"),
        (project / ".claude/skills", "in-claude"),
    ):
        _skill(folder, name)

    assert names <= skills.own_skill_names(provider, project, home=home, environ={})
    if provider != "opencode":
        assert "claude" not in skills.own_skill_names(provider, project, home=home, environ={})


def test_an_added_accounts_skills_are_in_its_own_folder(tmp_path: Path) -> None:
    """The account's variable moves the CLI's folder, so the first account's skills are not its own."""
    home = tmp_path / "home"
    _skill(home / ".pi/agent/skills", "first")
    _skill(tmp_path / "added/skills", "second")

    names = skills.own_skill_names("pi", None, home=home, environ={"PI_CODING_AGENT_DIR": str(tmp_path / "added")})

    assert "second" in names
    assert "first" not in names
