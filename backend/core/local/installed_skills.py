"""List the skills that the coding CLIs of this computer have, with the CLI each one comes from.

The list only reads folders. It leaves out the skills that a CLI ships with, and the skills of
plugins, which ``installed_plugins`` lists. ``find_skill`` finds those too, so the user can read them.

No setting turns a skill off in every CLI, so Skynet renames the skill's file: a CLI finds only
``SKILL.md``, not ``SKILL.md.off``. The folder stays in its place, so the links to it still work.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import os
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from ..config import settings
from ..platform_compat import IS_WINDOWS, is_link
from ..service_gateway.agents.skills import (
    MANAGED_SKILLS_DIR,
    MAX_SKILL_BYTES,
    SKILL_FILE,
    Skill,
    _load_skill,
    _project_dirs,
    _skill_dirs,
    discover_skills,
)
from . import wsl_engine, wsl_home
from .installed_plugins import installed_plugins, places
from .trash import move_to_trash

MAX_FILES = 200
_SKIPPED_DIRS = frozenset({"node_modules", "__pycache__"})
_OPEN = "/usr/bin/open"
# Linux has no one safe way to open a file, so the screen hides the actions there.
CAN_OPEN = IS_WINDOWS or sys.platform == "darwin"
_OFF = ".off"
_OFF_LIST = "skills-off.json"
_CHANGE = threading.Lock()
_KEEP = threading.Lock()
# Skills by id, each with the time its file changed. Only ``kept_skill`` uses them.
_KEPT: dict[str, tuple[int, InstalledSkill]] = {}


def _off_path(path: Path) -> Path:
    """Return the name of a skill's file while the skill is off.

    Args:
        path: The skill's file.

    Returns:
        The same path with ``.off`` at its end.
    """
    return path.with_name(path.name + _OFF)


@dataclass
class SkillCopy:
    """One place where a CLI has a skill.

    Attributes:
        slug: The CLI's logo slug.
        cli: The CLI's name.
        path: The skill's file, by its name while the skill is on.
    """

    slug: str
    cli: str
    path: Path


@dataclass
class InstalledSkill:
    """One skill of the user.

    Attributes:
        skill: The parsed skill.
        copies: Every place that has it, first found first.
        enabled: False while its files have their ``.off`` names.
        deletable: True when the user put every copy there: no plugin and no policy owns one.
        plugin: True for a skill that a plugin brings, which the user can only read.
    """

    skill: Skill
    copies: list[SkillCopy] = field(default_factory=list)
    enabled: bool = True
    deletable: bool = False
    plugin: bool = False

    @property
    def sources(self) -> list[tuple[str, str]]:
        """Return the ``(logo slug, CLI name)`` of each CLI that has it, first found first."""
        return list(dict.fromkeys((copy.slug, copy.cli) for copy in self.copies))

    @property
    def path(self) -> Path:
        """Return the skill's file, by its name while the skill is on."""
        return Path(self.skill.path)

    @property
    def file(self) -> Path:
        """Return the skill's file as it is on the disk now."""
        return self.path if self.enabled else _off_path(self.path)

    @property
    def editable(self) -> bool:
        """Tell whether the user may turn it on and off: a plugin's switch is its own, a policy stays on."""
        managed = (
            (MANAGED_SKILLS_DIR, wsl_home.managed_folder()) if wsl_home.holds(self.path) else (MANAGED_SKILLS_DIR,)
        )
        return not self.plugin and not any(copy.path.is_relative_to(one) for copy in self.copies for one in managed)

    @property
    def id(self) -> str:
        """Return an id that stays the same while the file stays in its place."""
        return hashlib.sha256(wsl_home.name(self.path).encode()).hexdigest()[:32]


def _skill_roots(home: Path, codex: Path) -> list[tuple[str, str, Path]]:
    """Return the skills folder of each CLI except Claude Code.

    Args:
        home: The user's home folder.
        codex: The Codex folder.

    Returns:
        ``(logo slug, CLI name, folder)`` rows.
    """
    gemini = home / ".gemini"
    return [
        ("codex-cli", "Codex", codex / "skills"),
        ("codex-cli", "Codex", home / ".agents" / "skills"),
        ("copilot", "Copilot", home / ".copilot" / "skills"),
        ("acp:cursor", "Grok Build", home / ".cursor" / "skills"),
        ("acp:cursor", "Grok Build", home / ".grok" / "skills"),
        ("antigravity", "Antigravity", gemini / "config" / "skills"),
        ("antigravity", "Antigravity", gemini / "antigravity-cli" / "skills"),
        ("opencode", "OpenCode", home / ".config" / "opencode" / "skills"),
        ("acp:factory-droid", "Factory Droid", home / ".factory" / "skills"),
        ("kiro", "Kiro", home / ".kiro" / "skills"),
        ("pi", "Pi", home / ".pi" / "agent" / "skills"),
        ("fx", "fx", home / ".fx" / "skills"),
    ]


# The other folders where a CLI finds skills by itself: under the home folder, and under the chat's project.
_AGENTS = ".agents/skills"
_SHARED_ROOTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "codex-cli": ((), (_AGENTS,)),
    "opencode": ((".claude/skills", _AGENTS), (".opencode/skills", ".claude/skills", _AGENTS)),
    "copilot": ((_AGENTS,), (".github/skills", ".claude/skills", _AGENTS)),
    "acp:factory-droid": ((_AGENTS,), (".factory/skills", _AGENTS)),
    "kiro": ((_AGENTS,), (".kiro/skills", _AGENTS)),
}
# The variable that moves the folder of an added account, and the folder that it replaces.
_MOVED = {
    "pi": ("PI_CODING_AGENT_DIR", ".pi/agent"),
    "fx": ("FX_HOME", ".fx"),
    "antigravity": ("GEMINI_HOME", ".gemini"),
}


def own_skill_names(
    provider_id: str, project: Path | None, *, home: Path | None = None, environ: Mapping[str, str] | None = None
) -> set[str]:
    """Return the names of the skills that a CLI loads itself, so Skynet does not list them again.

    Args:
        provider_id: The CLI's chat provider.
        project: The chat's folder, or ``None``.
        home: The user's home folder; the process home by default.
        environ: The environment of the CLI's account, which can move its folder.

    Returns:
        The names. Claude Code is not here: its provider has the ``own_skills`` capability.
    """
    home, environ = places(home, environ)
    codex = Path(environ.get("CODEX_HOME") or home / ".codex")
    roots = [root for slug, _, root in _skill_roots(home, codex) if slug == provider_id]
    variable, usual = _MOVED.get(provider_id, ("", ""))
    if moved := environ.get(variable):
        roots = [Path(moved) / root.relative_to(home / usual) for root in roots]
    in_home, in_project = _SHARED_ROOTS.get(provider_id, ((), ()))
    roots += [home / part for part in in_home]
    claude = Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    roots += [folder / part for folder in _project_dirs(project, home, claude) for part in in_project]
    return {name for root in roots for name, _ in _skill_dirs(root)}


def _off_list() -> Path:
    """Name the file that lists the skills that are off.

    Returns:
        The file. Each Linux system has its own.
    """
    name = _OFF_LIST
    if wsl_engine.is_on():
        name = f"skills-off-{hashlib.sha256(settings.engine_wsl_distro.encode()).hexdigest()[:16]}.json"
    return Path(settings.local_state_dir) / name


def _off_records() -> list[dict[str, Any]]:
    """Read which skills Skynet turned off.

    Returns:
        ``{name, copies: [{slug, cli, path}]}`` rows; empty when there is no readable list.
    """
    try:
        found = json.loads(_off_list().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    records = [record for record in found if _is_off_record(record)] if isinstance(found, list) else []
    if wsl_engine.is_on():
        for copy in (copy for record in records for copy in record["copies"]):
            copy["path"] = str(wsl_home.local(copy["path"]))
    return records


def _is_off_record(record: Any) -> bool:
    """Tell whether a row of the list has the form that ``set_enabled`` writes.

    Args:
        record: The row.

    Returns:
        False for a row that a person or a crash damaged.
    """
    if not isinstance(record, dict) or not isinstance(record.get("name"), str):
        return False
    copies = record.get("copies")
    return isinstance(copies, list) and all(
        isinstance(copy, dict) and all(isinstance(copy.get(key), str) for key in ("slug", "cli", "path"))
        for copy in copies
    )


def _save_off_records(records: list[dict[str, Any]]) -> None:
    """Write which skills are off, without the ones whose files are back or gone.

    A skill behind a link that leads nowhere now stays: its disk can come back.

    Args:
        records: The rows, as ``_off_records`` returns them.
    """
    kept = [record for record in records if any(_waits(Path(copy["path"])) for copy in record["copies"])]
    # The copy of the Linux files is in another folder after each start, so the list has the Linux paths.
    kept = [
        {**record, "copies": [{**copy, "path": wsl_home.name(copy["path"])} for copy in record["copies"]]}
        for record in kept
    ]
    target = _off_list()
    target.parent.mkdir(parents=True, exist_ok=True)
    draft = target.with_name(f"{target.name}.new")
    draft.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
    draft.replace(target)


def _is_off(path: Path) -> bool:
    """Tell whether a skill's file has its ``.off`` name now.

    Args:
        path: The skill's file, by its name while the skill is on.

    Returns:
        True when only the ``.off`` file is there.
    """
    return not path.is_file() and _off_path(path).is_file()


def _waits(path: Path) -> bool:
    """Tell whether a skill is off, or can still be off on a disk that is not there now.

    Args:
        path: The skill's file, by its name while the skill is on.

    Returns:
        Whether its record must stay.
    """
    return _is_off(path) or any(
        wsl_home.is_lost(parent) or (is_link(parent) and not parent.exists()) for parent in path.parents
    )


def _own_entry(path: Path, folders: list[Path], commands: Path) -> Path | None:
    """Find the user's own folder or file that holds one copy of a skill.

    Args:
        path: The skill's file, by its name while the skill is on.
        folders: The skills folders that the user fills.
        commands: Claude Code's commands folder.

    Returns:
        The skill's folder (or the link to it) or the command's file; ``None`` for a copy that a
        plugin or a policy owns.
    """
    # The list of off skills is a file, so its paths can hold anything.
    if ".." in path.parts:
        return None
    if path.name == SKILL_FILE and path.parent.parent in folders:
        return path.parent
    return path if path.is_relative_to(commands) else None


def _delete_target(path: Path, folders: list[Path], commands: Path) -> Path | None:
    """Find what to delete for one copy of a skill.

    Args:
        path: The skill's file, by its name while the skill is on.
        folders: The skills folders that the user fills.
        commands: Claude Code's commands folder.

    Returns:
        As ``_own_entry``, but ``None`` too for a command that is behind a linked folder: its real file is
        somewhere else and is not Skynet's to delete.
    """
    entry = _own_entry(path, folders, commands)
    if entry is None or entry.parent in folders:
        return entry
    if wsl_home.is_behind_link(entry.parent, commands):
        return None
    return entry if entry.parent.resolve().is_relative_to(commands.resolve()) else None


def _own_folders(home: Path, environ: Mapping[str, str]) -> tuple[list[Path], Path]:
    """List the folders where the user puts skills.

    Args:
        home: The user's home folder.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The skills folders, and Claude Code's commands folder.
    """
    claude = Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    codex = Path(environ.get("CODEX_HOME") or home / ".codex")
    return [claude / "skills", *(root for _, _, root in _skill_roots(home, codex))], claude / "commands"


def installed_skills(*, home: Path | None = None, environ: Mapping[str, str] | None = None) -> list[InstalledSkill]:
    """List the user's own skills, each one time, with the ones that Skynet turned off.

    Args:
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The skills, sorted by name.
    """
    home, environ = places(home, environ)
    codex = Path(environ.get("CODEX_HOME") or home / ".codex")
    folders, commands = _own_folders(home, environ)
    found: dict[tuple[str, str, str, bool], InstalledSkill] = {}

    def add(slug: str, cli: str, skill: Skill | None, *, enabled: bool = True) -> None:
        """Add a skill, or only its copy when another CLI has the same one.

        Args:
            slug: The CLI's logo slug.
            cli: The CLI's name.
            skill: The skill, or ``None`` for a file that cannot be read.
            enabled: False for a skill that is off.
        """
        if skill is None:
            return
        # Links and plain copies are both one skill to the user, so the text decides, not the path.
        key = (skill.name, skill.description, skill.body, enabled)
        entry = found.setdefault(key, InstalledSkill(skill, enabled=enabled))
        entry.copies.append(SkillCopy(slug, cli, Path(skill.path)))

    managed = wsl_home.managed_folder() / ".claude" / "skills" if wsl_home.holds(home) else MANAGED_SKILLS_DIR
    for skill in discover_skills(None, home=home, environ=environ, managed_dir=managed, plugins=False):
        add("claude-code", "Claude Code", skill)
    owners: dict[Path, tuple[str, str]] = {}
    for slug, cli, root in _skill_roots(home, codex):
        owners[root] = (slug, cli)
        for name, path in _skill_dirs(root):
            add(slug, cli, _load_skill(name, path, {}))
    for record in _off_records():
        for copy in record["copies"]:
            path = Path(copy["path"])
            if not _own_entry(path, folders, commands) or not _is_off(path):
                continue
            skill = _load_skill(record["name"], _off_path(path), {})
            # The record keeps the CLI's name of that day, and ``~/.grok`` had its own then.
            slug, cli = owners.get(path.parent.parent, (copy["slug"], copy["cli"]))
            add(slug, cli, skill and dataclasses.replace(skill, path=path), enabled=False)
    for entry in found.values():
        entry.deletable = all(_delete_target(copy.path, folders, commands) for copy in entry.copies)
    return sorted(found.values(), key=lambda entry: entry.skill.name.casefold())


def _rename(old: Path, new: Path) -> bool:
    """Give a skill's file another name. An old version that an update left under that name goes to the trash.

    Args:
        old: The file.
        new: Its new path.

    Returns:
        False when the file is not there.

    Raises:
        OSError: The file keeps its name.
    """
    if wsl_home.holds(old):
        return wsl_home.rename(old, new)
    if not old.is_file():
        return False
    if new.exists():
        move_to_trash([new])
    old.rename(new)
    return True


def set_enabled(entry: InstalledSkill, enabled: bool) -> None:
    """Turn a skill on or off in every CLI that has it.

    Args:
        entry: The skill.
        enabled: True to turn it on.

    Raises:
        OSError: A file cannot be renamed. The files that were renamed first get their names back,
            except one that is locked by then. An old leftover file stays in the trash.
    """
    if entry.enabled == enabled:
        return
    if not entry.editable:
        raise PermissionError(str(entry.path))
    with _CHANGE:
        records = _off_records()
        paths = {str(copy.path) for copy in entry.copies}
        if not enabled:
            copies = [{"slug": copy.slug, "cli": copy.cli, "path": str(copy.path)} for copy in entry.copies]
            records.append({"name": entry.skill.name, "copies": copies})
        done: list[tuple[Path, Path]] = []
        try:
            for copy in entry.copies:
                old, new = copy.path, _off_path(copy.path)
                if enabled:
                    old, new = new, old
                # A link to a folder that was renamed a moment ago needs nothing more.
                if _rename(old, new):
                    done.append((old, new))
            if enabled:
                # Another CLI's copy of the skill can have its own text, and then it stays off.
                for record in records:
                    record["copies"] = [copy for copy in record["copies"] if copy["path"] not in paths]
            if wsl_home.holds(entry.path):
                wsl_home.view()
            _save_off_records(records)
        except OSError:
            for old, new in reversed(done):
                # One file that stays must not keep the others from their names.
                with contextlib.suppress(OSError):
                    _rename(new, old)
            raise


def delete_skill(entry: InstalledSkill, *, home: Path | None = None, environ: Mapping[str, str] | None = None) -> None:
    """Move every copy of a skill to the Trash.

    Args:
        entry: The skill.
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Raises:
        OSError: A plugin or a policy owns a copy, or a file did not move.
    """
    folders, commands = _own_folders(*places(home, environ))
    targets: list[Path] = []
    for copy in entry.copies:
        target = _delete_target(copy.path, folders, commands)
        if target is None:
            raise PermissionError(str(copy.path))
        if target == copy.path and not entry.enabled:
            target = _off_path(target)
        targets.append(target)
    with _CHANGE:
        if wsl_home.holds(entry.path):
            wsl_home.remove(targets)
            _save_off_records(_off_records())
            return
        # A link to a skill that the user keeps somewhere else goes; the skill it points to stays.
        links = [target for target in targets if is_link(target)]
        real = {target.resolve(): target for target in targets if target.exists() and not is_link(target)}
        if real:
            move_to_trash(list(real.values()))
        for link in links:
            link.unlink(missing_ok=True)
        _save_off_records(_off_records())


def _plugin_skills() -> list[InstalledSkill]:
    """List the skills of every plugin.

    Returns:
        One entry for each file, which the user can only read.
    """
    return [
        InstalledSkill(file.skill, [SkillCopy(copy.slug, copy.cli, Path(file.skill.path))], plugin=True)
        for plugin in installed_plugins()
        for copy in plugin.copies
        for file in copy.skills
    ]


def find_skill(skill_id: str) -> InstalledSkill | None:
    """Find one skill of the user or of a plugin.

    Args:
        skill_id: Its id.

    Returns:
        The skill, or ``None`` when it is gone.
    """
    return next(
        (entry for source in (installed_skills, _plugin_skills) for entry in source() if entry.id == skill_id), None
    )


def _changed_at(entry: InstalledSkill) -> int | None:
    """Return when a skill's file changed.

    Args:
        entry: The skill.

    Returns:
        The time in nanoseconds, or ``None`` when the file is gone.
    """
    try:
        return entry.file.stat().st_mtime_ns
    except OSError:
        return None


def kept_skill(skill_id: str) -> InstalledSkill | None:
    """Find one skill to read, with no new look at every folder while its file stays the same.

    Args:
        skill_id: Its id.

    Returns:
        The skill, or ``None`` when it is gone.
    """
    # Under the lock, the requests of one opened skill share one look.
    with _KEEP:
        kept = _KEPT.get(skill_id)
        if kept and _changed_at(kept[1]) == kept[0]:
            return kept[1]
        _KEPT.pop(skill_id, None)
        for source in (installed_skills, _plugin_skills):
            entries = {entry.id: entry for entry in source()}
            for key, entry in entries.items():
                if (changed := _changed_at(entry)) is not None:
                    _KEPT[key] = (changed, entry)
            if skill_id in entries:
                return entries[skill_id]
    return None


def summary(entry: InstalledSkill) -> dict[str, Any]:
    """Describe one skill for the list.

    Args:
        entry: The skill.

    Returns:
        ``{id, name, description, path, sources, enabled, editable, deletable}``, with ``~`` for the
        home folder in the path.
    """
    home, path = Path.home(), entry.path
    if wsl_home.holds(path):
        home, path = PurePosixPath(settings.engine_wsl_home), PurePosixPath(wsl_home.name(path))
    return {
        "id": entry.id,
        "name": entry.skill.name,
        "description": entry.skill.description,
        "path": f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path),
        "sources": [{"slug": slug, "name": name} for slug, name in entry.sources],
        "enabled": entry.enabled,
        "editable": entry.editable,
        "deletable": entry.deletable,
    }


def skill_files(entry: InstalledSkill) -> list[str]:
    """List the files of one skill, its own file first.

    Args:
        entry: The skill.

    Returns:
        At most ``MAX_FILES`` paths inside the skill's folder. Hidden files and links that leave the
        folder are not in the list.
    """
    main = entry.path.name
    if main != SKILL_FILE:
        # A legacy command is one file in a folder that all commands share.
        return [main]
    root = entry.path.parent.resolve()
    files: list[str] = []
    for folder, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith(".") and name not in _SKIPPED_DIRS)
        for filename in sorted(filenames):
            path = Path(folder) / filename
            relative = path.relative_to(root).as_posix()
            if filename.startswith(".") or relative in {main, main + _OFF} or not path.resolve().is_relative_to(root):
                continue
            files.append(relative)
        if len(files) >= MAX_FILES:
            break
    return [main, *files[: MAX_FILES - 1]]


def _markdown_file(entry: InstalledSkill) -> Path | None:
    """Find the real Markdown file of a skill.

    Args:
        entry: The skill.

    Returns:
        The file, or ``None`` when a link named ``SKILL.md`` points to a file of another type, such as a
        program or a key.
    """
    path = entry.file.resolve()
    return path if path.name.lower().removesuffix(_OFF).endswith(".md") and path.is_file() else None


def read_skill_file(entry: InstalledSkill, file: str, *, raw: bool = False) -> str | None:
    """Read one text file of a skill.

    Args:
        entry: The skill.
        file: A path from ``skill_files``.
        raw: Give the skill's own file as it is on the disk, with its frontmatter.

    Returns:
        The text, or ``None`` for a file that is not in the list, not text or too large.
    """
    main = file == entry.path.name
    path = _markdown_file(entry) if main else entry.path.parent.resolve() / file
    if path is None:
        return None
    if main and not raw:
        # The frontmatter is in the list already as the name and the description.
        return entry.skill.body
    if not main and file not in skill_files(entry):
        return None
    try:
        if path.stat().st_size > MAX_SKILL_BYTES:
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return None if "\x00" in text else text


async def _run_open(*args: str) -> bool:
    """Run the Mac's ``open`` command.

    Args:
        args: Its arguments.

    Returns:
        True when it worked.
    """
    process = await asyncio.create_subprocess_exec(
        _OPEN, *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    return await process.wait() == 0


def _start_file(path: Path) -> bool:
    """Open a Markdown file or a folder with its Windows app.

    Args:
        path: The file or folder.

    Returns:
        True when Windows started the app.
    """
    try:
        os.startfile(path)  # ty: ignore[missing-attribute]
    except OSError:
        return False
    return True


def _open_in_wsl(entry: InstalledSkill, reveal: bool) -> bool:
    """Open a skill of the Linux system with its Windows app. The copy here would lose the user's changes.

    Args:
        entry: The skill.
        reveal: Show it in its folder instead.

    Returns:
        True when Windows started the app.
    """
    path = wsl_engine.real_path(wsl_home.name(entry.file))
    # The link can lead to another file than at the last look.
    if path is None or not path.lower().removesuffix(_OFF).endswith(".md"):
        return False
    shown = path if entry.enabled and not reveal else path.rpartition("/")[0]
    return _start_file(Path(wsl_engine.windows_name(shown)))


async def open_skill(entry: InstalledSkill, *, reveal: bool) -> bool:
    """Open a skill's Markdown file in the user's editor, or show it in its folder.

    Args:
        entry: The skill.
        reveal: Show it in its folder instead.

    Returns:
        True when the system did it; always False on Linux.
    """
    # The system starts programs too, and a link named SKILL.md can point to one.
    path = _markdown_file(entry)
    if path is None or not CAN_OPEN:
        return False
    if wsl_home.holds(path):
        return await asyncio.to_thread(_open_in_wsl, entry, reveal)
    if IS_WINDOWS:
        # No Windows app owns ``.off`` files, so a skill that is off opens as its folder.
        return await asyncio.to_thread(_start_file, path if entry.enabled and not reveal else entry.file.parent)
    if reveal:
        return await _run_open("-R", str(entry.file))
    # No Mac app owns ``.off`` files either, but its text editor opens them.
    return (entry.enabled and await _run_open(str(path))) or await _run_open("-t", str(path))
