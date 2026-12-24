"""The commands that a project's own files add, read as data.

A CLI that starts in a folder can load the plugins, hooks and MCP servers of that folder. So a command list never
starts a CLI there. These files give the project's commands before the user sends the first message: only for the
CLIs whose documents describe the format, and with no code of the project. After a turn, the CLI's own list adds
the rest.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# A repository can hold any number of files of any size.
_MAX_ENTRIES = 2000
_MAX_FILES = 200
_MAX_DEPTH = 4
_HEAD_BYTES = 8192
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


@dataclass(frozen=True)
class _Files:
    """Where one CLI reads a project's commands.

    Attributes:
        commands: Folders of ``<name>.md`` files.
        skills: Folders of ``<name>/SKILL.md`` files.
        separator: What joins a subfolder and a command's name.
        named: Whether a skill needs a ``name`` in its frontmatter; else its folder can name it.
    """

    commands: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    separator: str = "/"
    named: bool = False


# From each vendor's documents. Pi reads a project's files only after its own trust decision, and the other CLIs
# document no list format, so their project commands show after the first turn.
_FILES = {
    "claude-code": _Files((".claude/commands",), (".claude/skills",), ":"),
    "codex-cli": _Files(skills=(".agents/skills",), named=True),
    "copilot": _Files(skills=(".github/skills", ".agents/skills", ".claude/skills"), named=True),
    "opencode": _Files((".opencode/commands", ".opencode/command")),
}


def _head(path: str, root: str) -> dict[str, Any] | None:
    """Read the frontmatter of a file that is inside the project.

    Args:
        path: The file.
        root: The project's real path.

    Returns:
        The fields, ``{}`` without a readable frontmatter, or ``None`` when the file does not count.
    """
    real = os.path.realpath(path)
    if not real.startswith(root.rstrip(os.sep) + os.sep):
        return None
    try:
        # A named pipe must not block the read.
        handle = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return None
        text = os.read(handle, _HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        os.close(handle)
    match = _FRONTMATTER.match(text)
    try:
        fields = yaml.safe_load(match.group(1)) if match else None
    except (yaml.YAMLError, ValueError, RecursionError):
        fields = None
    return fields if isinstance(fields, dict) else {}


def _walk(base: str, budget: Iterator[int], depth: int = 0) -> Iterator[os.DirEntry[str]]:
    """Go through a folder and its subfolders, without the linked ones.

    Args:
        base: The folder.
        budget: Gives one number for each entry that may still be seen.
        depth: How deep the folder is.

    Yields:
        The entries that are no folder.
    """
    try:
        with os.scandir(base) as entries:
            seen = sorted((entry for _, entry in zip(budget, entries, strict=False)), key=lambda entry: entry.name)
    except OSError:
        return
    for entry in seen:
        if not entry.is_dir(follow_symlinks=False):
            yield entry
        elif depth < _MAX_DEPTH:
            yield from _walk(entry.path, budget, depth + 1)


def _found(root: Path, files: _Files) -> Iterator[tuple[str, str, bool]]:
    """Find the files that can name a command.

    Args:
        root: The project's real path.
        files: Where the CLI reads them.

    Yields:
        The path, the name that the path gives, and whether it is a skill.
    """
    budget = iter(range(_MAX_ENTRIES))
    # A linked folder can lead out of the project, so only a real one is read.
    for folder in files.skills:
        base = root / folder
        if base.resolve() != base:
            continue
        try:
            with os.scandir(base) as entries:
                names = sorted(entry.name for _, entry in zip(budget, entries, strict=False))
        except OSError:
            continue
        for name in names:
            yield str(base / name / "SKILL.md"), name, True
    for folder in files.commands:
        base = root / folder
        if base.resolve() != base:
            continue
        for entry in _walk(str(base), budget):
            if entry.name.endswith(".md"):
                name = os.path.relpath(entry.path, base).removesuffix(".md")
                yield entry.path, name.replace(os.sep, files.separator), False


def read_project_commands(provider_id: str, folder: Path) -> list[dict[str, Any]]:
    """Read the commands of a project's files. Nothing of the project runs.

    Args:
        provider_id: The chat's CLI.
        folder: The project's folder.

    Returns:
        ``{name, description, hint}`` rows for :func:`core.local.cli_commands.clean`; none for a CLI whose format
        is not documented.
    """
    files = _FILES.get(provider_id)
    if files is None:
        return []
    root = folder.resolve()
    rows: list[dict[str, Any]] = []
    for path, name, skill in _found(root, files):
        fields = _head(path, str(root))
        if fields is None or fields.get("user-invocable") is False:
            continue
        given = fields.get("name") if skill else None
        if skill and files.named and not given:
            continue
        rows.append(
            {"name": given or name, "description": fields.get("description"), "hint": fields.get("argument-hint")}
        )
        if len(rows) == _MAX_FILES:
            break
    return rows
