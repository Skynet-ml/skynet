"""The commands that a project's own files add, read as data.

A CLI that starts in a folder can load the plugins, hooks and MCP servers of that folder. So a command list never
starts a CLI there. These files give the project's commands before the user sends the first message: only for the
CLIs whose documents describe the format, and with no code of the project. After a turn, most CLIs send their own
list, which adds the rest; Claude sends none, so its plugin commands work only when the user types them.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

import yaml

from ..safe_paths import check_links, is_redirect, open_below

logger = logging.getLogger(__name__)

# A repository can hold any number of files of any size.
_MAX_ENTRIES = 2000
_MAX_FILES = 200
_MAX_DEPTH = 4
_HEAD_BYTES = 8192
_MAX_YAML_DEPTH = 8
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


def _fields(text: str) -> dict[str, str]:
    """Read the top-level text fields of a frontmatter.

    This reads the parser's events and builds no objects, because a small file can grow without an end through
    aliases and merge keys.

    Args:
        text: The YAML.

    Returns:
        The text and true/false fields, and a list as it is written. A field of another kind is left out.

    Raises:
        yaml.YAMLError: The text is not valid, has an alias or is nested too deeply.
    """
    loader = yaml.SafeLoader(text)
    fields: dict[str, str] = {}
    depth = 0
    key: str | None = None
    start = 0
    while loader.check_event():
        event = loader.get_event()
        if isinstance(event, yaml.AliasEvent):
            raise yaml.YAMLError("An alias is not read")
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
            start = event.start_mark.index if depth == 2 else start
            if depth > _MAX_YAML_DEPTH:
                raise yaml.YAMLError("The nesting is too deep")
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
            if depth == 1:
                # `argument-hint: [file]` is a list in YAML, but the author means the text.
                if key and isinstance(event, yaml.SequenceEndEvent) and text[start] == "[":
                    fields[key] = text[start : event.end_mark.index]
                key = None
        elif isinstance(event, yaml.ScalarEvent) and depth == 1:
            if key is None:
                key = event.value
                continue
            tag = loader.resolve(yaml.ScalarNode, event.value, event.implicit)
            if tag in ("tag:yaml.org,2002:str", "tag:yaml.org,2002:bool"):
                fields[key] = event.value
            key = None
    return fields


def _real(path: str | os.PathLike[str]) -> str:
    """Follow the links of a path, but not to a server, because Windows would send the user's login there.

    Args:
        path: The path.

    Returns:
        The real path, or ``""`` when a link leads to a server.
    """
    try:
        check_links(path)
    except OSError:
        return ""
    return os.path.realpath(path)


def _head(path: str, root: str) -> dict[str, str] | None:
    """Read the frontmatter of a file that is inside the project.

    Args:
        path: The file.
        root: The project's real path.

    Returns:
        The fields, ``{}`` without a readable frontmatter, or ``None`` when the file does not count.
    """
    real = _real(path)
    if not real.startswith(root.rstrip(os.sep) + os.sep):
        return None
    try:
        with open_below(root, os.path.relpath(real, root).replace(os.sep, "/")) as file:
            text = file.read(_HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return None
    match = _FRONTMATTER.match(text)
    try:
        return _fields(match.group(1)) if match else {}
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError):
        return {}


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
        elif depth < _MAX_DEPTH and not is_redirect(entry):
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
        # `resolve()` raises on a link that leads to itself.
        if _real(base) != str(base):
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
        if _real(base) != str(base):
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
    if not (real := _real(folder)):
        return []
    root = Path(real)
    rows: list[dict[str, Any]] = []
    for path, name, skill in islice(_found(root, files), _MAX_FILES):
        try:
            fields = _head(path, str(root))
        except Exception:
            # The files belong to the project, so any fault costs only the file that has it.
            logger.warning("A project command file cannot be read", exc_info=True)
            continue
        if fields is None or fields.get("user-invocable", "").lower() in ("false", "no", "off"):
            continue
        given = fields.get("name") if skill else None
        if skill and files.named and not given:
            continue
        rows.append(
            {"name": given or name, "description": fields.get("description"), "hint": fields.get("argument-hint")}
        )
    return rows
