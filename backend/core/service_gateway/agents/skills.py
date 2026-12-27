"""Find the user's installed Claude Code skills and give the chat agent a ``Skill`` tool.

The Mac app's chat finds skills the way the Claude Code app does, in the same
order, so the same skills appear: managed policy skills, the user's skills
(``~/.claude/skills``), the project's ``.claude/skills`` folders from the chat
folder up to the git root, the legacy ``commands`` folders, and the skills of
each enabled plugin. Unlike Claude Code, a parent folder counts only inside
the home folder, so a shared folder such as ``/tmp`` gives no skills. A skill is ``<root>/<name>/SKILL.md`` with YAML
frontmatter. The first source wins a name clash.

The system prompt lists each skill as ``- name: description``. The ``Skill``
tool returns the skill body with its arguments filled in, as Claude Code
sends it. :func:`discover_skills` is for local mode only: a hosted server must
never read its own home folder as if it were the user's. ``web_skills`` finds
the skills of a hosted chat.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path, PurePath
from typing import Any

import dspy
import yaml
from markdown_it import MarkdownIt

SKILL_TOOL = "Skill"
SKILL_FILE = "SKILL.md"
MANAGED_SKILLS_DIR = Path("/Library/Application Support/ClaudeCode/.claude/skills")
# Claude Code skips skill files above this size.
MAX_SKILL_BYTES = 1_000_000
# Claude Code cuts each listed description to this many characters.
MAX_DESCRIPTION_CHARS = 1536
# Claude Code keeps the whole listing near this many characters.
LISTING_BUDGET_CHARS = 8000
FALLBACK_DESCRIPTION_CHARS = 100
# Skill text can come from a repository or an upload, so reading it needs bounds.
MAX_FRONTMATTER_CHARS = 64_000
MAX_FRONTMATTER_DEPTH = 32
MAX_ARGUMENT_NAMES = 100
MAX_FILLED_CHARS = 4_000_000
LISTING_HEADER = "The following skills are available for use with the Skill tool:"
_PLUGIN_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]")
# The first line takes no newline in its spaces: with one, a file of blank lines takes quadratic time.
_FRONTMATTER_RE = re.compile(r"\A---[^\S\n]*\n(?:(.*?)\n)?---\s*(?:\n|\Z)", re.DOTALL)
_FRONTMATTER_START_RE = re.compile(r"[\s\ufeff]*---")
# The fields that keep a skill from the model, each with the values that clearly do not.
_HIDING_FIELDS = {
    "disable-model-invocation": r"no|off|false|'false'|\"false\"",
    "paths": r"\[\s*\]|null|~",
}
_UNSTORABLE_RE = re.compile(r"[\x00\ud800-\udfff]")
# The chat shows these parts of a message as cards, not as text.
_CARDS = ("pasted_text", "attached_file", "line_comment")
_CARD_TAG_RE = re.compile(rf"<({'|'.join(_CARDS)})\b[^<>]*>|</({'|'.join(_CARDS)})>")
# The two join rules join text pieces two at a time, which takes quadratic memory or time. `_prose` joins them once.
# The image rule parses a label again at each level of nested images. Without it an image reads as a link, and a
# mention counts in neither.
_MARKDOWN = (
    MarkdownIt("commonmark").enable(["table", "strikethrough"]).disable(["fragments_join", "text_join", "image"])
)
# The API sets no length limit on a message, and the parse of hostile text takes quadratic time: 100,000
# characters of `<!--` take 25 seconds.
_PROSE_LIMIT = 10_000
# An escape or an HTML entity that a cut left open.
_OPEN_ESCAPE_RE = re.compile(r"(?:\\|&#?\w{0,40})\Z")
# Text that can start a code span, a link or an HTML tag. The parser leaves it as text when nothing closes it.
_OPEN_MARK_RE = re.compile(r"[`\[<]")
# The start of a link definition, up to its title or the end of the block. The label can still be open. The address
# follows the parser: `\>` does not end `<...>`, and a backslash takes a tab into the address.
_DEFINITION_RE = re.compile(
    r"""\[(?:\\.|[^\\\[\]])*+(?:\\?\Z|\]:[ \t\n]*+(?:<(?:\\.|[^\\<>\n])*+>?|(?!<)(?:\\[^ \n]|[^ \t\n])*+)[ \t\n]*+(?:["'(]|\Z))""",
    re.DOTALL,
)
# Text that reads differently in a table header: a cell end, a code span, or HTML at the start of the line.
_TABLE_MARK_RE = re.compile(r"[|`]|\A[^\w$]*<")
# A `*`, `~` or `_` that can start or end emphasis. A `_` between two letters cannot.
_EMPHASIS_MARK_RE = re.compile(r"[*~]|(?<![^\W_])_|_(?![^\W_])")
_EMPHASIS = {f"{name}_{side}" for name in ("em", "strong", "s") for side in ("open", "close")}
_OVERRIDE_OFF = "off"
_OVERRIDE_NAME_ONLY = "name-only"
_OVERRIDE_USER_ONLY = "user-invocable-only"


@dataclass(frozen=True)
class Skill:
    """One installed skill.

    Attributes:
        name: The name the model invokes it by.
        description: The listed description, ``when_to_use`` included.
        path: The skill's ``SKILL.md`` (or legacy command file).
        body: The text after the frontmatter.
        arguments: Named arguments from the frontmatter, in order.
        model_invocable: False when the model may not call it.
        name_only: True when the listing shows only the name.
        conditional: True when the skill waits for files that match ``paths``.
    """

    name: str
    description: str
    path: PurePath
    body: str
    arguments: tuple[str, ...] = ()
    model_invocable: bool = True
    name_only: bool = False
    conditional: bool = False

    @property
    def base_dir(self) -> PurePath:
        """Return the folder that holds the skill."""
        return self.path.parent


class _FrontmatterLoader(yaml.SafeLoader):
    """Load frontmatter with no aliases and little nesting.

    A few hundred bytes of nested aliases or merge keys grow to gigabytes, and
    deep nesting ends in a ``RecursionError``.
    """

    def __init__(self, stream: str) -> None:
        """Start at the top level.

        Args:
            stream: The YAML text.
        """
        super().__init__(stream)
        self._depth = 0

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node | None:
        """Compose one node, unless it is an alias or too deep.

        Args:
            parent: The node that holds it.
            index: Its place in the parent.

        Returns:
            The node.

        Raises:
            yaml.YAMLError: The node is an alias or is nested too deep.
        """
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("Frontmatter aliases are not supported.")
        if self._depth >= MAX_FRONTMATTER_DEPTH:
            raise yaml.YAMLError("The frontmatter is nested too deep.")
        self._depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1


@dataclass
class _Found:
    """The skills found so far, with the names and real paths they took."""

    skills: list[Skill] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    real_paths: set[str] = field(default_factory=set)


def _read_json(path: Path) -> dict[str, Any]:
    """Read a JSON object file.

    Args:
        path: The file.

    Returns:
        Its object, or ``{}`` when it is missing or not an object.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _merged_settings(config_dir: Path, project_dirs: Iterable[Path]) -> dict[str, Any]:
    """Merge the user and project settings keys that skill loading reads.

    Args:
        config_dir: The user's Claude config folder.
        project_dirs: Project folders, outermost first.

    Returns:
        ``{"enabledPlugins": {...}, "skillOverrides": {...}}``; later files win.
    """
    files = [config_dir / "settings.json"]
    for project in project_dirs:
        files += [project / ".claude" / "settings.json", project / ".claude" / "settings.local.json"]
    merged: dict[str, dict[str, Any]] = {"enabledPlugins": {}, "skillOverrides": {}}
    for path in files:
        data = _read_json(path)
        for key, target in merged.items():
            value = data.get(key)
            if isinstance(value, dict):
                target.update(value)
    return merged


def _hiding_fields(block: str) -> dict[str, Any]:
    """Find the fields that hide a skill in frontmatter that is not valid YAML.

    Many real files have such frontmatter, for example ``argument-hint: [a] [b]``, so that alone
    hides nothing. A hiding field counts unless its value is a clear "no".

    Args:
        block: The text of the frontmatter.

    Returns:
        ``True`` for each field that hides the skill.
    """
    return {
        name: True
        for name, clear in _HIDING_FIELDS.items()
        for value in re.findall(
            rf"""(?:\A|[\r\n\x85\u2028\u2029{{,])[ \t]*["']?{name}["']?[ \t]*:([^\r\n\x85\u2028\u2029]*)""", block
        )
        if not re.fullmatch(rf"\s+(?:{clear})\s*(?:\s#.*)?", value, re.IGNORECASE)
    }


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a skill file into its frontmatter and body.

    Args:
        text: The whole file.

    Returns:
        The frontmatter fields and the body. Frontmatter that cannot be read gives only the
        fields that hide the skill.
    """
    text = text.removeprefix("\ufeff")
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return (_hiding_fields(text) if _FRONTMATTER_START_RE.match(text) else {}), text
    body = text[match.end() :]
    block = match.group(1) or ""
    if len(block) > MAX_FRONTMATTER_CHARS:
        return _hiding_fields(block), body
    try:
        fields = yaml.load(block, Loader=_FrontmatterLoader)
        # A very long number loads but has no text, at any depth.
        str(fields)
    except Exception:
        # The YAML constructors raise almost any error for a wrong value: IndexError, KeyError,
        # AttributeError and TypeError too. One bad file must not break the list or the turn.
        return _hiding_fields(block), body
    if fields is None:
        return {}, body
    return (fields if isinstance(fields, dict) else _hiding_fields(block)), body


def _fallback_description(body: str) -> str:
    """Take the first non-empty body line as the description, as Claude Code does.

    Args:
        body: The skill body.

    Returns:
        The line without leading ``#`` marks, cut to 100 characters. A line of dashes does not count.
    """
    for line in body.splitlines():
        line = line.strip("\ufeff \t").lstrip("#").strip()
        if line.strip("-"):
            return line[:FALLBACK_DESCRIPTION_CHARS]
    return ""


def frontmatter_name(text: str) -> str:
    """Read the ``name`` field of a skill file.

    Args:
        text: The file text.

    Returns:
        The name, or an empty string without one.
    """
    fields = _split_frontmatter(text)[0]
    return str(fields.get("name") or "").strip()


def _argument_names(value: Any) -> tuple[str, ...]:
    """Read the ``arguments`` frontmatter field.

    Args:
        value: A list of names, a list of ``{name}`` dicts, or a space-separated string.

    Returns:
        The argument names in order, at most ``MAX_ARGUMENT_NAMES``.
    """
    if isinstance(value, str):
        return tuple(value.split()[:MAX_ARGUMENT_NAMES])
    if isinstance(value, list):
        names = [item.get("name") if isinstance(item, dict) else item for item in value]
        return tuple(str(name) for name in names if name)[:MAX_ARGUMENT_NAMES]
    return ()


def _load_skill(name: str, path: Path, overrides: Mapping[str, Any]) -> Skill | None:
    """Read one skill file.

    Args:
        name: The invoke name.
        path: The ``SKILL.md`` or command file.
        overrides: The ``skillOverrides`` setting.

    Returns:
        The skill, or ``None`` when it is too large, unreadable or turned off.
    """
    override = overrides.get(name)
    if override == _OVERRIDE_OFF:
        return None
    try:
        if path.stat().st_size > MAX_SKILL_BYTES:
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return parse_skill(name, path, text, override)


def parse_skill(name: str, path: PurePath, text: str, override: Any = None) -> Skill:
    """Read the text of one skill file.

    Args:
        name: The invoke name.
        path: Where the file is, on this machine or in the chat's sandbox.
        text: The file text.
        override: Its ``skillOverrides`` value.

    Returns:
        The skill.
    """
    fields, body = _split_frontmatter(text)
    description = str(fields.get("description") or "").strip() or _fallback_description(body)
    if when := str(fields.get("when_to_use") or "").strip():
        description = f"{description} - {when}" if description else when
    # A YAML escape can write a NUL or half a character, which no request or table can hold.
    description = _UNSTORABLE_RE.sub("", description)
    return Skill(
        name=name,
        description=description,
        path=path,
        body=body,
        arguments=_argument_names(fields.get("arguments")),
        # A quoted "true" is text, so only a clear "no" lets the model start the skill.
        model_invocable=str(fields.get("disable-model-invocation") or False).strip().lower() == "false"
        and override != _OVERRIDE_USER_ONLY,
        name_only=override == _OVERRIDE_NAME_ONLY,
        conditional=bool(fields.get("paths")),
    )


def _add(found: _Found, name: str, path: Path, overrides: Mapping[str, Any]) -> None:
    """Add one skill unless its name or real file is already taken.

    Args:
        found: The skills found so far.
        name: The invoke name.
        path: The skill file.
        overrides: The ``skillOverrides`` setting.
    """
    real = os.path.realpath(path)
    if name in found.names or real in found.real_paths:
        return
    skill = _load_skill(name, path, overrides)
    if skill is None:
        return
    found.names.add(name)
    found.real_paths.add(real)
    found.skills.append(skill)


def _skill_dirs(root: Path, *, skip: frozenset[str] = frozenset()) -> list[tuple[str, Path]]:
    """List the ``<name>/SKILL.md`` skills of one skills folder, sorted by name.

    Args:
        root: The skills folder.
        skip: Folder names to leave out.

    Returns:
        ``(name, SKILL.md path)`` pairs for each folder or link that holds one.
    """
    try:
        entries = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return []
    pairs = []
    for entry in entries:
        if entry.name in skip or entry.name.startswith("."):
            continue
        if not (entry.is_dir() or entry.is_symlink()):
            continue
        skill_file = Path(entry.path) / SKILL_FILE
        if skill_file.is_file():
            pairs.append((entry.name, skill_file))
    return pairs


def _command_files(root: Path) -> list[tuple[str, Path]]:
    """List the legacy commands of one ``commands`` folder, sorted by name.

    A ``*.md`` file is one command, and a folder with ``SKILL.md`` is one skill.
    Commands in subfolders take ``folder:name`` names, as in Claude Code.

    Args:
        root: The commands folder.

    Returns:
        ``(name, file)`` pairs.
    """
    if not root.is_dir():
        return []
    pairs = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        here = Path(dirpath)
        prefix = here.relative_to(root).parts
        if SKILL_FILE in filenames and here != root:
            pairs.append((":".join(prefix), here / SKILL_FILE))
            dirnames.clear()
            continue
        dirnames[:] = [name for name in dirnames if not name.startswith(".")]
        pairs.extend(
            (":".join([*prefix, filename.removesuffix(".md")]), here / filename)
            for filename in filenames
            if filename.endswith(".md") and not filename.startswith(".")
        )
    return sorted(pairs)


def _git_root(start: Path) -> Path | None:
    """Find the folder that holds ``.git`` at or above ``start``.

    Args:
        start: The project folder.

    Returns:
        The git root, or ``None`` outside a repository.
    """
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return folder
    return None


def _main_checkout(git_root: Path) -> Path | None:
    """Find the main repository of a git worktree.

    Args:
        git_root: A git root whose ``.git`` may be a worktree link file.

    Returns:
        The main checkout, or ``None`` when ``git_root`` is not a worktree.
    """
    link = git_root / ".git"
    if not link.is_file():
        return None
    try:
        line = link.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    gitdir = (git_root / line.removeprefix("gitdir:").strip()).resolve()
    # A worktree's gitdir is <main>/.git/worktrees/<name>.
    if gitdir.parent.name != "worktrees" or gitdir.parent.parent.name != ".git":
        return None
    return gitdir.parent.parent.parent


def _project_dirs(project: Path | None, home: Path, config_dir: Path) -> list[Path]:
    """List the project folders whose ``.claude`` folders count, nearest first.

    Args:
        project: The chat's folder, or ``None``.
        home: The user's home folder.
        config_dir: The user's Claude config folder, which is never a project folder.

    Returns:
        The folders from ``project`` up to its git root, then the main checkout
        of a worktree. Only ``project`` itself and folders inside the home
        folder count.
    """
    if project is None:
        return []
    project = project.resolve()
    stop = _git_root(project)

    def owned(folder: Path) -> bool:
        """Tell whether a folder other than ``project`` may give skills.

        A folder outside the home folder can be shared (``/tmp``,
        ``/Users/Shared``) or another user's, and any app can put skills there.

        Args:
            folder: A parent folder or the main checkout.

        Returns:
            True for a folder inside the home folder, not the home folder itself.
        """
        return folder != home and folder.is_relative_to(home)

    folders: list[Path] = []
    for folder in (project, *project.parents):
        if folder != project and not owned(folder):
            break
        if (folder / ".claude").resolve() != config_dir.resolve():
            folders.append(folder)
        if folder == stop:
            break
    if stop is not None and (main := _main_checkout(stop)) is not None and owned(main) and main not in folders:
        folders.append(main)
    return folders


def _marketplace_entry(marketplaces: Mapping[str, Any], plugin_id: str) -> dict[str, Any]:
    """Read what a marketplace says about one of its plugins.

    Args:
        marketplaces: The user's known marketplaces, by name.
        plugin_id: The plugin as ``name@marketplace``.

    Returns:
        The plugin's marketplace entry, or an empty mapping when there is none.
    """
    name, _, marketplace = plugin_id.partition("@")
    known = marketplaces.get(marketplace)
    if not isinstance(known, dict) or not known.get("installLocation"):
        return {}
    plugins = _read_json(Path(known["installLocation"]) / ".claude-plugin" / "marketplace.json").get("plugins")
    for entry in plugins if isinstance(plugins, list) else []:
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry
    return {}


def _paths(value: object) -> list[str]:
    """Read a manifest field that holds one path or a list of paths.

    Args:
        value: The field value.

    Returns:
        The paths.
    """
    return [str(path) for path in (value if isinstance(value, list) else [value]) if path]


def _load_plugin(
    found: _Found,
    root: Path,
    default_name: str,
    overrides: Mapping[str, Any],
    entry: Mapping[str, Any] | None = None,
) -> None:
    """Add the skills and commands of one plugin folder.

    Args:
        found: The skills found so far.
        root: The plugin folder.
        default_name: The plugin name when its manifest has none.
        overrides: The ``skillOverrides`` setting.
        entry: What the plugin's marketplace says about it.
    """
    entry = entry or {}
    manifest = _read_json(root / ".claude-plugin" / "plugin.json") or _read_json(root / "plugin.json")
    plugin = _PLUGIN_NAME_RE.sub("-", str(manifest.get("name") or default_name))
    if (root / SKILL_FILE).is_file():
        # A plugin with a root SKILL.md is itself one skill.
        _add(found, plugin, root / SKILL_FILE, overrides)
    listed = _paths(entry.get("skills"))
    # Many plugins can share one repository. Then the marketplace entry, not the
    # folder, says which skills belong to this plugin.
    if listed and (not manifest or entry.get("strict") is False):
        roots = [root / path for path in listed]
    else:
        roots = [root / "skills", *(root / path for path in [*_paths(manifest.get("skills")), *listed])]
    for skills_root in roots:
        if (skills_root / SKILL_FILE).is_file():
            _add(found, f"{plugin}:{_PLUGIN_NAME_RE.sub('-', skills_root.name)}", skills_root / SKILL_FILE, overrides)
            continue
        for name, path in _skill_dirs(skills_root):
            _add(found, f"{plugin}:{_PLUGIN_NAME_RE.sub('-', name)}", path, overrides)
    for name, path in _command_files(root / "commands"):
        _add(found, f"{plugin}:{name}", path, overrides)


def _synced_root(config_dir: Path, state_file: Path) -> Path | None:
    """Find the synced plugins folder of the signed-in Claude account.

    Args:
        config_dir: The user's Claude config folder.
        state_file: Claude Code's global state file, which names the signed-in account.

    Returns:
        ``plugins/synced/<organization>_<account>``, or ``None`` when no account is signed in.
    """
    state = _read_json(state_file)
    account = state.get("oauthAccount")
    if not isinstance(account, dict) or not account.get("organizationUuid") or not account.get("accountUuid"):
        return None
    root = config_dir / "plugins" / "synced" / f"{account['organizationUuid']}_{account['accountUuid']}"
    return root if root.is_dir() else None


def _plugin_skills(
    found: _Found, config_dir: Path, state_file: Path, enabled: Mapping[str, Any], overrides: Mapping[str, Any]
) -> None:
    """Add the skills of each installed or account-synced plugin that is not turned off.

    Args:
        found: The skills found so far.
        config_dir: The user's Claude config folder.
        state_file: Claude Code's global state file.
        enabled: The ``enabledPlugins`` setting.
        overrides: The ``skillOverrides`` setting.
    """
    installed = _read_json(config_dir / "plugins" / "installed_plugins.json").get("plugins")
    if not isinstance(installed, dict):
        installed = {}
    marketplaces = _read_json(config_dir / "plugins" / "known_marketplaces.json")
    for plugin_id, records in sorted(installed.items()):
        if enabled.get(plugin_id) is False:
            continue
        record = records[0] if isinstance(records, list) and records else records
        if isinstance(record, dict) and record.get("installPath"):
            entry = _marketplace_entry(marketplaces, plugin_id)
            _load_plugin(found, Path(record["installPath"]), plugin_id.split("@", 1)[0], overrides, entry)
    if (synced := _synced_root(config_dir, state_file)) is None:
        return
    for folder in sorted(path for path in synced.iterdir() if path.is_dir()):
        meta = _read_json(synced / f"{folder.name}.meta.json")
        name = folder.name.split("~", 1)[0]
        if meta.get("installation_preference") == "disabled":
            continue
        if enabled.get(f"{name}@{meta.get('marketplace_name')}") is False:
            continue
        _load_plugin(found, folder, name, overrides)


def discover_skills(
    project: str | os.PathLike[str] | None,
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    managed_dir: Path = MANAGED_SKILLS_DIR,
    plugins: bool = True,
) -> list[Skill]:
    """Find the user's skills in Claude Code's order.

    Args:
        project: The chat's folder, or ``None`` for a chat with no folder.
        home: The user's home folder; the process home by default.
        environ: The environment; the process environment by default.
        managed_dir: The managed policy skills folder.
        plugins: False to leave out the skills that plugins bring.

    Returns:
        Every skill, first source first; a later skill with a taken name is dropped.
    """
    environ = os.environ if environ is None else environ
    home = (home or Path.home()).resolve()
    config_dir = Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    # Claude Code keeps its global state in the config folder only when CLAUDE_CONFIG_DIR moves it.
    state_file = config_dir / ".claude.json" if environ.get("CLAUDE_CONFIG_DIR") else home / ".claude.json"
    projects = _project_dirs(Path(project) if project else None, home, config_dir)
    settings = _merged_settings(config_dir, reversed(projects))
    overrides = settings["skillOverrides"]
    found = _Found()
    roots: list[tuple[Path, frozenset[str]]] = []
    if not environ.get("CLAUDE_CODE_DISABLE_POLICY_SKILLS"):
        roots.append((managed_dir, frozenset()))
    roots.append((config_dir / "skills", frozenset({"synced"})))
    roots += [(folder / ".claude" / "skills", frozenset()) for folder in projects]
    for root, skip in roots:
        for name, path in _skill_dirs(root, skip=skip):
            _add(found, name, path, overrides)
    for root in [config_dir / "commands", *(folder / ".claude" / "commands" for folder in projects)]:
        for name, path in _command_files(root):
            _add(found, name, path, overrides)
    if plugins:
        _plugin_skills(found, config_dir, state_file, settings["enabledPlugins"], overrides)
    return found.skills


def listed_skills(skills: Iterable[Skill]) -> list[Skill]:
    """Keep the skills the model may see and call.

    Args:
        skills: Every found skill.

    Returns:
        The model-invocable skills that wait for no file match.
    """
    return [skill for skill in skills if skill.model_invocable and not skill.conditional]


def skills_prompt(skills: Iterable[Skill], budget: int = LISTING_BUDGET_CHARS) -> str | None:
    """Write the skill listing for the system prompt, as Claude Code does.

    Args:
        skills: The listed skills.
        budget: The listing's character budget.

    Returns:
        The header and one ``- name: description`` line per skill, or ``None`` with no skills.
    """
    skills = list(skills)
    if not skills:
        return None

    def cut(text: str, limit: int) -> str:
        """Shorten a description to a limit, with an ellipsis when it is cut.

        Args:
            text: The description.
            limit: The most characters to keep.

        Returns:
            The description, or its start and an ellipsis.
        """
        return text if len(text) <= limit else f"{text[: max(limit - 1, 0)]}…"

    def lines(limit: int) -> list[str]:
        """Make one listing line per skill, with descriptions cut to a limit.

        Args:
            limit: The most description characters per skill; 0 or less lists the names only.

        Returns:
            The listing lines.
        """
        out = []
        for skill in skills:
            description = "" if skill.name_only or limit <= 0 else cut(skill.description, limit)
            out.append(f"- {skill.name}: {description}" if description else f"- {skill.name}")
        return out

    full = lines(MAX_DESCRIPTION_CHARS)
    if sum(len(line) + 1 for line in full) <= budget:
        return "\n".join([LISTING_HEADER, *full])
    # Over budget, the descriptions get shorter first, and names go only when they alone do not fit.
    names = sum(len(skill.name) + 5 for skill in skills)
    share = (budget - names) // len(skills)
    shortened = lines(share) if share >= 20 else lines(0)
    note = "Some descriptions are shortened. Call the Skill tool by name to read a skill in full."
    kept, used = [], 0
    for line in shortened:
        used += len(line) + 1
        if used > budget:
            break
        kept.append(line)
    if left_out := len(shortened) - len(kept):
        note += f" {left_out} more skills are not listed. The Skill tool runs them too, by name."
    return "\n".join([LISTING_HEADER, *kept, note])


def _fill_arguments(body: str, args: str, names: tuple[str, ...]) -> str:
    """Put the call's arguments into the skill body, as Claude Code does.

    Args:
        body: The skill body.
        args: The argument text.
        names: The skill's named arguments.

    Returns:
        The body with ``$ARGUMENTS``, ``$ARGUMENTS[n]``, ``$n`` and ``$<name>`` filled in, or
        with ``ARGUMENTS: <args>`` appended when it has no placeholder.
    """
    if body.count("$") * len(args) > MAX_FILLED_CHARS:
        return f"{body}\nARGUMENTS: {args}"
    parts = args.split()
    named = {name: str(index) for index, name in reversed(list(enumerate(names)))}

    def fill(match: re.Match[str]) -> str:
        """Give the text for one placeholder.

        Args:
            match: The placeholder.

        Returns:
            Its argument, or an empty string when the call has none.
        """
        if match.group() == "$ARGUMENTS":
            return args
        index = match.group("index") or match.group("number") or named[match.group("name")]
        return parts[int(index)] if len(index) < 9 and int(index) < len(parts) else ""

    # One pass: text from an argument is never read as a placeholder again.
    choices = "|".join(re.escape(name) for name in sorted(named, key=len, reverse=True)) or r"(?!)"
    pattern = rf"\$ARGUMENTS\[(?P<index>\d+)\]|\$ARGUMENTS|\$(?P<number>\d+)\b|\$(?P<name>{choices})\b"
    filled = re.sub(pattern, fill, body)
    if filled == body and args:
        filled = f"{body}\nARGUMENTS: {args}"
    return filled


def skill_text(skill: Skill, args: str, session_id: str) -> str:
    """Build the text Claude Code sends when a skill runs.

    Args:
        skill: The skill.
        args: The call's arguments.
        session_id: The chat id, for ``${CLAUDE_SESSION_ID}``.

    Returns:
        ``Base directory for this skill: <dir>`` and the filled-in body.
    """
    body = skill.body.replace("${CLAUDE_SKILL_DIR}", str(skill.base_dir)).replace("${CLAUDE_SESSION_ID}", session_id)
    return f"Base directory for this skill: {skill.base_dir}\n\n{_fill_arguments(body, args.strip(), skill.arguments)}"


def _without_cards(message: str) -> str:
    """Remove the pastes, files and line comments from a message, in linear time.

    Args:
        message: The message.

    Returns:
        The rest of the message. A tag that nothing closes stays as text.
    """
    last_close = {name: message.rfind(f"</{name}>") for name in _CARDS}
    kept, start, card = [], 0, ""
    for tag in _CARD_TAG_RE.finditer(message):
        opens, closes = tag.groups()
        if opens and not card and tag.end() <= last_close[opens]:
            kept.append(message[start : tag.start()])
            card = opens
        elif card and closes == card:
            start, card = tag.end(), ""
    return "\n\n".join([*kept, message[start:]])


def _prose(text: str, longest_name: int) -> list[tuple[str, int]]:
    """Take the pieces of a message that the chat shows as text, without code, links and cards.

    Args:
        text: The Markdown message without its cards.
        longest_name: The length of the longest skill name.

    Returns:
        The pieces in order, from the first ``_PROSE_LIMIT`` characters, each with the index where a name must end
        to count. The chat shows HTML as text, so it counts. After a cut, no name counts that follows an open mark
        in its block, which later text can close. No name counts that the text after the cut can continue.
    """
    cut = len(text) > _PROSE_LIMIT
    if cut:
        # The next line can make the last line a table header, which splits its code and HTML in another way. So
        # the cut moves back over a started `-|-` line, and to the first mark in the line that is then the last.
        text = _OPEN_ESCAPE_RE.sub("", text[:_PROSE_LIMIT]).rstrip("-:|> \t\r\n")
        line = max(text.rfind("\n"), text.rfind("\r")) + 1
        if mark := _TABLE_MARK_RE.search(text[line:]):
            text = text[: line + mark.start()].rstrip("-:|> \t\r\n")
    # An open mark can also take the end of an emphasis, so after a cut the `*` and `_` stay in the text.
    as_text = {"text", "text_special", *(_EMPHASIS if cut else ())}
    pieces = []
    lines = re.split(r"\r\n?|\n", text)
    ends = set()
    open_until = 0
    if cut:
        env = {}
        _MARKDOWN.block.parse("\n".join(lines), _MARKDOWN, env, [])
        maps = [found["map"] for found in [*env.get("references", {}).values(), *env.get("duplicate_refs", [])]]
        ends = {end for _, end in maps}
        # Text after the cut can undo a link definition in the last line. It must not make links in the text before.
        text = "\n".join(lines[: min((start for start, end in maps if end == len(lines)), default=len(lines))])
    for block in _MARKDOWN.parse(text, {}):
        start = block.map[0] if block.map else 0
        # The cut can hide the end of a link definition, or of its title on the next line. Its text is no prose, and
        # it can take each line up to an empty one, also lines that are other blocks here.
        if (
            cut
            and block.type == "inline"
            and start >= open_until
            and (_DEFINITION_RE.match(block.content) or (block.content.startswith(('"', "'", "(")) and start in ends))
        ):
            open_until = next((n for n in range(start, len(lines)) if not lines[n].strip(" \t")), len(lines))
        in_definition = start < open_until
        if block.type == "html_block":
            pieces.append((block.content, 0 if in_definition else len(block.content)))
        in_link = after_link = False
        in_mark = in_definition
        for kind, tokens in groupby(
            block.children or [], lambda token: "text" if token.type in as_text else token.type
        ):
            if kind in ("link_open", "link_close"):
                in_link = kind == "link_open"
                # The cut can hide the `)` of `[r](u)`, whose `[r]` is then a link of its own.
                after_link = cut and not in_link
            elif kind in ("text", "html_inline"):
                piece = "".join(token.content or token.markup for token in tokens)
                in_mark = in_mark or (after_link and piece.startswith("("))
                after_link = False
                end = 0 if in_mark else len(piece)
                if cut and kind == "text" and (mark := _OPEN_MARK_RE.search(piece)):
                    end = min(end, mark.start())
                    in_mark = True
                if not in_link:
                    pieces.append((piece, end))
    if cut and pieces:
        piece, end = pieces[-1]
        pieces[-1] = (piece, min(end, len(piece.rstrip(".:\\")) - longest_name - 1))
    return pieces


def mentioned_skills(message: str, skills: Iterable[Skill]) -> list[Skill]:
    """Find the skills the user named as ``$name`` in a message.

    The chat shows the same names as tokens: ``skill-mentions.ts`` has the same rule, and
    ``skill_mention_cases.json`` holds the cases that both sides test.

    Args:
        message: The user's message.
        skills: Every found skill; a user may name one the model may not call.

    Returns:
        Each named skill once, in message order. The skills from a message over ``_PROSE_LIMIT`` are a subset of
        the skills that the same message names without the limit.
    """
    by_name = {skill.name: skill for skill in skills}
    # An HTML entity can write the `$`.
    if not by_name or not ("$" in message or "&" in message):
        return []
    # A skill picked from the composer's @ menu arrives as `$name`, as in Codex. A name can hold any letter and
    # a space, and it can end a sentence. Japanese and similar text puts no space after a name, so there an
    # ASCII name ends at the first other letter, and no space is needed before the `$`. A web address comes
    # first in the pattern, so a `$name` in it is skipped.
    names = "|".join(
        re.escape(name) + (r"(?![.:]*[A-Za-z0-9_-])" if name[-1:].isascii() else r"(?![\w-]|[.:]+\w)")
        for name in sorted(by_name, key=len, reverse=True)
    )
    mention = re.compile(rf"(?:[Hh][Tt]{{2}}[Pp][Ss]?://|[Ww]{{3}}\.)[^\s<]*|(?<![A-Za-z0-9_$])\$({names})")
    text = _without_cards(message)
    cut = len(text) > _PROSE_LIMIT
    found = []
    for piece, end in _prose(text, max(map(len, by_name))):
        for match in mention.finditer(piece):
            name = match[1]
            if not name or match.end() > end:
                continue
            # After a cut, emphasis and links are not sure. One can split this name, or hide a longer name here.
            longer = [other for other in by_name if other != name and other.startswith(name)] if cut else []
            if cut and _EMPHASIS_MARK_RE.search(name):
                continue
            if any(_OPEN_MARK_RE.search(other) or piece.startswith(other, match.start(1)) for other in longer):
                continue
            found.append(name)
    return [by_name[name] for name in dict.fromkeys(found)]


def mentions_prompt(skills: Iterable[Skill], session_id: str) -> str | None:
    """Give the agent the skills the user picked, as Claude Code runs a ``/skill``.

    Args:
        skills: The skills the user named.
        session_id: The chat id.

    Returns:
        Each skill's instructions under a header, or ``None`` with no skills.
    """
    parts = [f'<skill name="{skill.name}">\n{skill_text(skill, "", session_id)}\n</skill>' for skill in skills]
    if not parts:
        return None
    header = "The user picked these skills for this message. Follow their instructions:"
    return "\n\n".join([header, *parts])


def skill_tool(
    skills: Iterable[Skill], session_id: str, load: Callable[[Skill], Skill | None] | None = None
) -> dspy.Tool:
    """Build the ``Skill`` tool over the listed skills.

    Args:
        skills: The skills the model may call.
        session_id: The chat id.
        load: Reads a skill again when it is called; ``None`` from it means that the skill is gone or off now.

    Returns:
        The unwrapped tool.
    """
    by_name = {skill.name: skill for skill in skills}

    async def run_skill(skill: str, args: str = "") -> dict[str, Any]:
        """Run one skill.

        Args:
            skill: The skill name.
            args: Optional arguments.

        Returns:
            ``{"result": "Launching skill: <name>", "instructions": ...}``, or ``{"error": ...}``.
        """
        name = skill.strip().lstrip("/")
        found = by_name.get(name)
        if found is not None and load is not None:
            found = await asyncio.to_thread(load, found)
        if found is None:
            return {"error": f"Unknown skill: {name}. Use a name from the skill list."}
        return {"result": f"Launching skill: {name}", "instructions": skill_text(found, args or "", session_id)}

    return dspy.Tool(
        run_skill,
        name=SKILL_TOOL,
        desc=(
            "Run a skill from the skill list in the system prompt. When a skill fits the task, call this tool "
            "first and then follow the instructions it returns."
        ),
        arg_desc={
            "skill": "The skill name, for example review or pdf-viewer:open.",
            "args": "Optional arguments for the skill.",
        },
    )
