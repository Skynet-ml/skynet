"""Show the skills and plugins of the Linux system in which the engine runs, and change them there.

Windows cannot check the links of Linux files through ``\\\\wsl.localhost``. So the Linux system lists its own files,
and this module keeps a copy of the ones that the Settings pages read, in a private folder that ends with the process.
The readers of ``installed_plugins`` and ``installed_skills`` then read the copy as they read a home folder. A change
never goes to the copy: it runs in the Linux system, and the next look brings it here.

No link is in the copy. A linked skill is a plain folder in it, and so is a linked folder of a plugin. A link that
leaves the folders of the plugins is left out.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import os
import re
import shlex
import shutil
import tempfile
import threading
import time
import tomllib
import uuid
from bisect import bisect_left
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath

from ..config import settings
from . import cli_settings, wsl_engine, wsl_files

logger = logging.getLogger(__name__)

# One opened page asks for several lists, and each look starts some processes.
_FRESH_SECONDS = 10.0
_LOOK_SECONDS = 30.0
_CHANGE_SECONDS = 20.0
_MAX_FILE_BYTES = 1_000_000
# ``~/.claude.json`` holds the history of every project.
_MAX_SETTINGS_BYTES = 32_000_000
_MAX_BYTES = 200_000_000
_MAX_ENTRIES = 20_000
# A marketplace can be any folder of the user, also a large project.
_MAX_FOREIGN_ENTRIES = 5_000
# A linked folder can hold links to others. That counts in the commands folder and in a plugin.
_LINK_ROUNDS = 3
# All folders together that are in the copy one more time for a link in a plugin.
_MAX_LINKED_ENTRIES = 10_000
_PREFIX = "wsl-home-"
_MANAGED = "/etc/claude-code"
# Windows cannot write these names, and a control character breaks the lines of the answers.
_BAD_NAME = re.compile(r'[<>:"|?*\\\x00-\x1f\x7f]|[ .]$|^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)', re.IGNORECASE)
_SKILL_NAMES = frozenset({"SKILL.md", "SKILL.md.off"})
# The skills folders below the home folder, except those of Claude Code and Codex, which a setting can move.
_SKILLS = (
    ".agents/skills",
    ".copilot/skills",
    ".cursor/skills",
    ".grok/skills",
    ".gemini/config/skills",
    ".gemini/antigravity-cli/skills",
    ".config/opencode/skills",
    ".factory/skills",
    ".kiro/skills",
    ".pi/agent/skills",
    ".fx/skills",
)
_PROGRAMS = ("claude", "codex")
_FOLDERS = ("CLAUDE_CONFIG_DIR", "CODEX_HOME")

# The real path of ``$1`` in ``r``. It is empty for a path with a line end, which could add a line to the answer.
_REAL = r"""
real() {
  r=$(readlink -f "$1" && echo .) || r=
  r=${r%??}
  case $r in *'
'*) r= ;; esac
}
"""
# One line for each link: what it leads to, its name, the real path, and the checksum of a file.
_LINKS = (
    _REAL
    + r"""
for l; do
  real "$l"
  if [ -n "$r" ] && [ -d "$r" ]; then printf 'L\td\t%s\t%s\n' "$l" "$r"
  elif [ -n "$r" ] && [ -f "$r" ]; then
    [ -n "$(find "$r" -size -@BLOCKS@)" ] && printf 'L\tf\t%s\t%s\t%s\n' "$l" "$r" "$(cksum < "$r")"
  else printf 'L\tx\t%s\n' "$l"; fi
done
exit 0
""".replace("@BLOCKS@", str(_MAX_FILE_BYTES // 512 + 1))
)
# ``cksum`` has no other end than a line for its names, so a name with a line end is left out with all below it.
# The C locale lets ``find`` compare the bytes, also of a name that is not UTF-8.
_WALK = f"""
export LC_ALL=C
{_REAL}
walk() {{
  printf 'R\\t%s\\n' "$1"
  cd "$2" 2>/dev/null || return 0
  real .
  [ -n "$r" ] || return 0
  printf 'T\\t%s\\n' "$r"
  find . \\( -name node_modules -o -name .git -o -name __pycache__ -o -name '*
*' \\) -prune \\
    -o -type d -exec printf 'D\\t%s\\n' {{}} + \\
    -o -type l -exec sh -c {shlex.quote(_LINKS)} sh {{}} + \\
    -o -type f -size -{_MAX_FILE_BYTES // 512 + 1} -exec cksum {{}} + 2>/dev/null | head -n {_MAX_ENTRIES + 1}
}}
"""


class UnreachableError(OSError):
    """The Linux system did not answer, so nobody knows which skills and plugins it has."""


class _Look:
    """What one look found.

    Attributes:
        files: The checksum and size of each file, by its Linux path.
        real: The real path of each file and folder, by its Linux path.
        folders: The folders, by their Linux paths.
        links: For the Linux path of each linked folder, the folder that it leads to. ``None`` for one that is not
            below the same listed folder.
        lost: The links that lead nowhere.
        programs: The CLIs that the engine can start, by name.
    """

    def __init__(self) -> None:
        """Start with nothing."""
        self.files: dict[str, str] = {}
        self.real: dict[str, str] = {}
        self.folders: set[str] = set()
        self.links: dict[str, str | None] = {}
        self.lost: set[str] = set()
        self.programs: dict[str, str] = {}


class _Copy:
    """The copy of this process."""

    base: Path | None = None
    key: tuple[str, ...] = ()
    look = _Look()
    until = 0.0
    failed = 0.0


_LOCK = threading.RLock()


def _base() -> Path:
    """Make the folder of the copy, and remove the ones that a crash left.

    Returns:
        The folder, with no link in its path.
    """
    if _Copy.base is None or not _Copy.base.is_dir():
        state = Path(settings.local_state_dir) if settings.local_state_dir else None
        if state:
            state.mkdir(parents=True, exist_ok=True)
            for old in state.glob(f"{_PREFIX}*"):
                shutil.rmtree(old, ignore_errors=True)
        made = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=state)).resolve()
        # Without this prefix, Windows refuses paths over 260 characters, and a plugin below the copy can have one.
        _Copy.base = Path(f"\\\\?\\{made}") if os.name == "nt" else made
        _Copy.look, _Copy.until = _Look(), 0.0
        atexit.register(shutil.rmtree, _Copy.base, ignore_errors=True)
    return _Copy.base


def local(path: str) -> Path:
    """Name the copy of a Linux path.

    Args:
        path: The Linux path.

    Returns:
        The path in the copy. Nothing is there when the path is not one that this module copies.
    """
    parts = PurePosixPath(path).parts[1:]
    if not wsl_engine.is_plain(path) or ".." in parts or any(_BAD_NAME.search(part) for part in parts):
        return _base() / ".none"
    return _base().joinpath(*parts)


def name(path: str | os.PathLike[str]) -> str:
    """Name a path as its own system does.

    Args:
        path: A path in the copy, or another path.

    Returns:
        The Linux path for a path in the copy; the same text for another path.
    """
    if _Copy.base is not None and (found := Path(path)).is_relative_to(_Copy.base):
        return str(PurePosixPath("/", *found.relative_to(_Copy.base).parts))
    return os.fspath(path)


def holds(path: Path) -> bool:
    """Tell whether a path is in the copy.

    Args:
        path: The path.

    Returns:
        False also before the first look.
    """
    return _Copy.base is not None and path.is_relative_to(_Copy.base)


def is_behind_link(path: Path, root: Path) -> bool:
    """Tell whether a folder comes from a linked folder in the Linux system.

    Args:
        path: A folder in the copy.
        root: The folder above it where the question ends.

    Returns:
        Whether it, or a folder between it and ``root``, is a link there.
    """
    between = (folder for folder in (path, *path.parents) if folder != root and folder.is_relative_to(root))
    return any(name(folder) in _Copy.look.links for folder in between)


def is_lost(path: Path) -> bool:
    """Tell whether a path in the copy is a link that leads nowhere in the Linux system.

    Args:
        path: The path.

    Returns:
        Whether the last look found such a link.
    """
    return name(path) in _Copy.look.lost


def managed_folder() -> Path:
    """Name the copy of the folder with the organization's settings for Claude Code.

    Returns:
        The path in the copy.
    """
    return local(_MANAGED)


def program(binary: str) -> str | None:
    """Find a CLI that the engine can start in the Linux system.

    Args:
        binary: ``claude`` or ``codex``.

    Returns:
        Its Linux path at the last look, or ``None``.
    """
    return _Copy.look.programs.get(binary)


def _config_folders() -> dict[str, str]:
    """Read which CLI folders the user moved in Skynet.

    Returns:
        The Linux paths by variable. A variable of Windows does not count for the engine.
    """
    chosen = {variable: cli_settings.folder_for(variable) for variable in _FOLDERS}
    return {variable: folder for variable, folder in chosen.items() if folder and wsl_engine.is_plain(folder)}


def variables() -> dict[str, str]:
    """Return the variables with which a CLI runs in the Linux system.

    Returns:
        The home folder, the search path, and the CLI folders that the user moved.
    """
    return {"HOME": settings.engine_wsl_home, "PATH": settings.engine_wsl_path, **_config_folders()}


def view() -> tuple[Path, Mapping[str, str]]:
    """Return the home folder of the Linux system as this computer can read it.

    Returns:
        The home folder in the copy, and the variables that name the moved CLI folders in the copy.

    Raises:
        UnreachableError: The Linux system did not answer.
        OSError: The copy cannot be written, or the files are too large.
    """
    moved = _config_folders()
    asked = time.monotonic()
    key = (settings.engine_wsl_distro, settings.engine_wsl_home, *(f"{one}={moved[one]}" for one in sorted(moved)))
    with _LOCK:
        base = _base()
        if _Copy.failed > asked:
            # The requests that waited for a look that failed share its answer.
            raise UnreachableError("The Linux system did not answer.")
        if key != _Copy.key or time.monotonic() >= _Copy.until:
            _Copy.until = 0.0
            try:
                _refresh(moved)
            except OSError:
                _Copy.failed = time.monotonic()
                raise
            _Copy.key, _Copy.until = key, time.monotonic() + _FRESH_SECONDS
        if not base.is_dir():
            raise UnreachableError("The copy is gone.")
    return local(settings.engine_wsl_home), {variable: str(local(folder)) for variable, folder in moved.items()}


def _ask(script: str, seconds: float = _LOOK_SECONDS) -> bytes:
    """Run a script in the Linux system.

    Args:
        script: The script.
        seconds: How long it may take.

    Returns:
        What it wrote.

    Raises:
        UnreachableError: It failed or took too long.
    """
    answer = wsl_engine._run(script, seconds)
    if answer is None:
        raise UnreachableError("The Linux system did not answer.")
    return answer


def _can_copy(path: str) -> bool:
    """Tell whether a path of the Linux system can be in the copy.

    Args:
        path: The Linux path.

    Returns:
        False for a name that this computer cannot write.
    """
    return local(path).name != ".none"


def _refresh(moved: Mapping[str, str]) -> None:
    """Make the copy the same as the Linux system.

    Args:
        moved: The CLI folders that the user moved.

    Raises:
        OSError: The Linux system did not answer, or the copy cannot be written.
    """
    home = settings.engine_wsl_home
    claude = moved.get("CLAUDE_CONFIG_DIR") or f"{home}/.claude"
    codex = moved.get("CODEX_HOME") or f"{home}/.codex"
    look = _Look()
    lists = {name: f"{claude}/plugins/{name}.json" for name in ("installed_plugins", "known_marketplaces")}
    single = [
        *(f"{claude}/{file}" for file in ("settings.json", "remote-settings.json")),
        f"{claude}/.claude.json" if "CLAUDE_CONFIG_DIR" in moved else f"{home}/.claude.json",
        *lists.values(),
        f"{codex}/config.toml",
        f"{home}/.gemini/config/config.json",
        *(f"{_MANAGED}/{file}" for file in ("managed-settings.json", "managed-mcp.json")),
    ]
    _look_at_files(look, single)
    _fetch(look, list(look.files))

    skills = [f"{claude}/skills", f"{claude}/commands", f"{codex}/skills", *(f"{home}/{one}" for one in _SKILLS)]
    skills.append(f"{_MANAGED}/.claude/skills")
    own = [
        *(f"{claude}/plugins/{one}" for one in ("cache", "synced", "marketplaces")),
        f"{codex}/plugins/cache",
        *(f"{codex}/.tmp/{one}" for one in ("plugins", "marketplaces")),
        f"{home}/.gemini/config/plugins",
        f"{_MANAGED}/managed-settings.d",
    ]
    _walk(look, [*skills, *own], skills, _MAX_ENTRIES)
    _walk(look, _foreign(local(lists["installed_plugins"]), local(lists["known_marketplaces"]), codex, own), [], None)
    _walk(look, _linked_plugins(look, f"{home}/.gemini/config/plugins"), [], None)
    for depth in range(_LINK_ROUNDS):
        # Only a folder that the user links into a skills folder is a skill. Below it, no other folder link counts.
        linked = [
            path
            for path in look.links.keys() - look.folders
            if (depth == 0 and path.rpartition("/")[0] in skills) or path.startswith(f"{claude}/commands/")
        ]
        if not linked:
            break
        _walk(look, linked, linked, _MAX_ENTRIES)
    _follow_links(look, skills)
    look.links = {path: target for path, target in look.links.items() if path in look.folders}
    _drop_old(look)
    _fetch(look, [path for path in look.files if path not in single], folders=True)
    _Copy.look = look


def _foreign(installed: Path, marketplaces: Path, codex: str, known: list[str]) -> list[str]:
    """List the folders outside the CLI folders that hold a plugin or a marketplace.

    Args:
        installed: The copy of Claude Code's list of plugins.
        marketplaces: The copy of its list of marketplaces.
        codex: The Codex folder.
        known: The folders that are in the copy already.

    Returns:
        The Linux paths.
    """
    found: list[str] = []
    for file, field in ((installed, "installPath"), (marketplaces, "installLocation")):
        with contextlib.suppress(OSError, ValueError):
            found += _values(json.loads(file.read_bytes()), field)
    with contextlib.suppress(OSError, ValueError):
        listed = tomllib.loads(local(f"{codex}/config.toml").read_bytes().decode()).get("marketplaces")
        for value in listed.values() if isinstance(listed, dict) else ():
            if isinstance(value, dict) and value.get("source_type") == "local":
                found.append(str(local(str(value.get("source")))))
    home = PurePosixPath(settings.engine_wsl_home)
    return sorted(
        path
        for path in {name(value) for value in found if holds(Path(value))}
        # A list that names the root or a whole home folder is damaged.
        if _can_copy(path) and not home.is_relative_to(path)
        if not any(PurePosixPath(path).is_relative_to(one) for one in known)
    )


def _linked_plugins(look: _Look, folder: str) -> list[str]:
    """List the plugins that the user keeps elsewhere and links into a folder of plugins.

    Args:
        look: What is there.
        folder: The folder of plugins.

    Returns:
        The links. One without a manifest is left out, because it can lead to a whole home folder.

    Raises:
        UnreachableError: The Linux system did not answer.
    """
    links = [path for path, target in look.links.items() if target is None and path.rpartition("/")[0] == folder]
    if not links:
        return []
    lines = [f"[ -f {shlex.quote(f'{path}/plugin.json')} ] && echo {index}" for index, path in enumerate(links)]
    return [links[int(index)] for index in _ask("\n".join([*lines, "exit 0\n"])).split()]


def _follow_links(look: _Look, skills: list[str]) -> None:
    """Put the folders that a plugin links in the place of the links.

    Only a folder below the same listed folder counts, so a plugin cannot bring other files of the user here. Each
    file keeps its real path, and the read checks that path again.

    Args:
        look: What is there. It gets the files and folders below each link.
        skills: The folders where the user puts skills. Their links have a rule of their own.
    """
    entries = sorted({*look.files, *look.folders, *look.links})
    room, size = _MAX_LINKED_ENTRIES, _MAX_BYTES - sum(int(value.split()[1]) for value in look.files.values())
    links = [
        path for path in look.links.keys() - look.folders if not path.startswith(tuple(f"{one}/" for one in skills))
    ]
    for _ in range(_LINK_ROUNDS):
        nested: list[str] = []
        # The short paths first: ``skills`` counts more than a link deep in a plugin.
        for link in sorted(links, key=lambda path: (path.count("/"), path)):
            target = look.links[link]
            if target is None or target not in look.folders:
                continue
            # ``0`` is the character after ``/``.
            below = entries[bisect_left(entries, f"{target}/") : bisect_left(entries, f"{target}0")]
            bytes_below = sum(int(look.files[path].split()[1]) for path in below if path in look.files)
            if len(below) >= room or bytes_below > size:
                logger.warning("A linked folder in a plugin of the Linux system is too large and is left out.")
                continue
            room, size = room - len(below) - 1, size - bytes_below
            look.folders.add(link)
            look.real[link] = look.real[target]
            for path in below:
                copied = link + path[len(target) :]
                if path in look.links:
                    # A link in the folder that it leads to would go on without end.
                    if not link.startswith(f"{target}/"):
                        look.links[copied] = look.links[path]
                        nested.append(copied)
                    continue
                look.real[copied] = look.real[path]
                if path in look.files:
                    look.files[copied] = look.files[path]
                else:
                    look.folders.add(copied)
        links = nested


def _values(value: object, field: str) -> Iterable[str]:
    """Find a field at any depth of a JSON value.

    Args:
        value: The JSON value.
        field: The field's name.

    Yields:
        Each text that the field has.
    """
    for key, item in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        if key == field and isinstance(item, str):
            yield item
        else:
            yield from _values(item, field)


def _look_at_files(look: _Look, paths: list[str]) -> None:
    """Look at single files, and at the CLIs that the engine can start.

    Args:
        look: Gets what is there.
        paths: The Linux paths.

    Raises:
        OSError: The Linux system did not answer, or a file is too large.
    """
    lines = [
        _REAL,
        'one() { real "$2"; [ -f "$r" ] || return 0; printf \'F\\t%s\\t%s\\t%s\\n\' "$1" "$(cksum < "$r")" "$r"; }',
        *(f"one {index} {shlex.quote(path)}" for index, path in enumerate(paths)),
        f"PATH={shlex.quote(settings.engine_wsl_path)}",
    ]
    for binary in _PROGRAMS:
        command = cli_settings.engine_program(cli_settings.PROGRAM_IDS[binary]) or binary
        lines.append(f"printf 'P\\t%s\\t%s\\n' {binary} \"$(command -v {shlex.quote(command)})\"")
    for line in _ask("\n".join([*lines, "exit 0\n"])).decode(errors="replace").split("\n"):
        match line.split("\t"):
            case ["P", key, value] if wsl_engine.is_plain(value):
                look.programs[key] = value
            case ["F", key, value, real] if value:
                if int(value.split()[1]) > _MAX_SETTINGS_BYTES:
                    raise OSError("A settings file is too large.")
                look.files[paths[int(key)]], look.real[paths[int(key)]] = value, real


def _walk(look: _Look, roots: list[str], collections: list[str], most: int | None) -> None:
    """List the files below some folders.

    Args:
        look: Gets what is there.
        roots: The folders. One that is a link counts as the folder that it leads to.
        collections: The ones where the user puts skills, in which ``SKILL.md`` can be a link to a file elsewhere.
        most: The most entries of one folder. ``None`` for a folder that the user can do without: a large one is
            left out.

    Raises:
        OSError: The Linux system did not answer, or a folder has too many files.
    """
    if not roots:
        return
    script = _WALK + "".join(f"(walk {index} {shlex.quote(root)})\n" for index, root in enumerate(roots)) + "exit 0\n"
    groups: list[tuple[str, list[str]]] = []
    for line in _ask(script).decode(errors="replace").split("\n"):
        if line.startswith("R\t"):
            groups.append((roots[int(line[2:])], []))
        elif line and groups:
            groups[-1][1].append(line)
    for root, lines in groups:
        if len(lines) > (most or _MAX_FOREIGN_ENTRIES):
            if most is None:
                logger.warning("A plugin folder of the Linux system has too many files and is left out.")
                continue
            raise OSError("A folder of the Linux system has too many files.")
        _read_lines(look, root, lines, root in collections)


def _read_lines(look: _Look, root: str, lines: list[str], collection: bool) -> None:
    """Read the answer about one folder.

    Args:
        look: Gets what is there.
        root: The folder.
        lines: The answer.
        collection: The user puts skills here.
    """
    top = ""
    for line in lines:
        # A name with a tab gives another number of fields, and is left out.
        fields = line.split("\t")
        if fields[0] == "T" and len(fields) == 2:
            top = fields[1]
        elif not top:
            return
        elif fields[0] == "D" and len(fields) == 2:
            if path := _below(root, fields[1]):
                look.folders.add(path)
                look.real[path] = _real_below(top, fields[1])
        elif fields[0] == "L":
            match fields[1:]:
                case ["x", found] if path := _below(root, found):
                    look.lost.add(path)
                case ["d", found, real] if path := _below(root, found):
                    look.links[path] = root + real[len(top) :] if f"{real}/".startswith(f"{top}/") else None
                case ["f", found, real, value] if path := _below(root, found):
                    if real.startswith(f"{top}/") or (collection and _is_skill_link(path, real)):
                        look.files[path], look.real[path] = value, real
        elif line[:1].isdigit() and len(parts := line.split(" ", 2)) == 3 and (path := _below(root, parts[2])):
            look.files[path], look.real[path] = f"{parts[0]} {parts[1]}", _real_below(top, parts[2])


def _real_below(top: str, found: str) -> str:
    """Join a name from ``find`` to the real path of its folder.

    Args:
        top: The real path of the folder.
        found: A name that :func:`_below` takes.

    Returns:
        The real path.
    """
    return top if found == "." else f"{top}/{found[2:]}"


def _is_skill_link(path: str, target: str) -> bool:
    """Tell whether a linked file is the text of a skill or a command.

    Args:
        path: The link.
        target: Its real file.

    Returns:
        False for a link to a file of another type, such as a program or a key.
    """
    texts = (".md", ".md.off")
    is_text = path.rpartition("/")[2] in _SKILL_NAMES or ("/commands/" in path and path.endswith(texts))
    return is_text and target.lower().endswith(texts)


def _below(root: str, found: str) -> str | None:
    """Join a name from ``find`` to its folder.

    Args:
        root: The folder.
        found: ``.`` or a path that starts with ``./``.

    Returns:
        The Linux path, or ``None`` for a name that cannot be in the copy.
    """
    if found == ".":
        return root
    path = f"{root}/{found[2:]}"
    return path if found.startswith("./") and _can_copy(path) else None


def _fetch(look: _Look, paths: list[str], *, folders: bool = False) -> None:
    """Bring the files that changed into the copy.

    Args:
        look: What is there now. A file that does not come loses its place in it.
        paths: The files.
        folders: Bring the times of the folders too; the newest folder is the version of a plugin in use.

    Raises:
        OSError: The Linux system did not answer, the files are too large, or the copy cannot be written.
    """
    wanted = [path for path in paths if _Copy.look.files.get(path) != look.files[path] or not local(path).is_file()]
    if sum(int(look.files[path].split()[1]) for path in wanted) > _MAX_BYTES:
        raise OSError("The files of the Linux system are too large.")
    made = sorted(look.folders) if folders else []
    if not wanted and not made:
        return
    for path in wanted:
        # A broken look must not make the next one trust these files.
        _Copy.look.files[path] = ""
    came: set[str] = set()
    stamps: dict[str, float] = {}
    paths = [*made, *wanted]
    try:
        # A file that changes during the read gets one more try.
        for _ in range(2):
            changed = []
            for found in wsl_files.read([look.real[path] for path in paths], _MAX_BYTES, _LOOK_SECONDS, _base()):
                path = paths[found.index]
                if found.kind == "changed":
                    changed.append(path)
                elif path in look.folders:
                    if found.kind == "folder":
                        stamps[path] = found.changed
                elif found.kind == "file":
                    _put(path, b"".join(found.content), found.changed)
                    came.add(path)
            paths = changed
    except (wsl_files.SilentError, wsl_files.ChangedError) as error:
        raise UnreachableError(str(error)) from error
    for path in wanted:
        if path not in came:
            del look.files[path]
            # The readers must not show an older content as the one of now.
            if local(path).is_file():
                local(path).unlink()
    # A folder gets its time last, because each new file changes it.
    for path in sorted(stamps, reverse=True):
        local(path).mkdir(parents=True, exist_ok=True)
    for path, changed in stamps.items():
        with contextlib.suppress(OSError):
            os.utime(local(path), (changed, changed))


def _put(path: str, content: bytes, changed: float) -> None:
    """Write one file of the copy in one step, so a reader never sees a half one.

    Args:
        path: The Linux path.
        content: Its content.
        changed: The time of its last change.
    """
    if path.endswith(("/installed_plugins.json", "/known_marketplaces.json")):
        content = _with_local_paths(content)
    target = local(path)
    if target.is_dir():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    draft = target.with_name(f".{uuid.uuid4().hex}.new")
    try:
        draft.write_bytes(content)
        os.utime(draft, (changed, changed))
        draft.replace(target)
    finally:
        draft.unlink(missing_ok=True)


def _with_local_paths(content: bytes) -> bytes:
    """Point Claude Code's lists of plugins and marketplaces to the copy.

    Args:
        content: The JSON text.

    Returns:
        The text with the folders of the copy, or the same text when it is damaged.
    """

    def change(pairs: list[tuple[str, object]]) -> dict[str, object]:
        """Change the two fields that hold a folder.

        Args:
            pairs: The fields of one object.

        Returns:
            The object.
        """
        return {
            key: str(local(value)) if key in ("installPath", "installLocation") and isinstance(value, str) else value
            for key, value in pairs
        }

    try:
        return json.dumps(json.loads(content, object_pairs_hook=change)).encode()
    except ValueError:
        return content


def _drop_old(look: _Look) -> None:
    """Remove what is gone in the Linux system from the copy.

    Args:
        look: What is there now.

    Raises:
        OSError: A file stays. The next look tries again.
    """
    for path in _Copy.look.files.keys() - look.files.keys():
        local(path).unlink(missing_ok=True)
    for path in sorted(_Copy.look.folders - look.folders, reverse=True):
        with contextlib.suppress(OSError):
            local(path).rmdir()


def _change(script: str, seconds: float = _CHANGE_SECONDS) -> bytes:
    """Change something in the Linux system, and look at the files again, also after a failure.

    Args:
        script: The script.
        seconds: How long it may take.

    Returns:
        What it wrote.

    Raises:
        OSError: It failed or took too long, or the files cannot be read again.
    """
    with _LOCK:
        _Copy.until = 0.0
        try:
            return _ask(script, seconds)
        finally:
            view()


def _trash_line(path: str) -> str:
    """Write the command that moves something to the trash of Skynet in the Linux system.

    Args:
        path: The Linux path.

    Returns:
        The command. It fails when the trash is a link.
    """
    trash = f"{settings.engine_wsl_home}/.skynet/trash"
    place, target = shlex.quote(trash), shlex.quote(f"{trash}/{PurePosixPath(path).name}-{uuid.uuid4().hex}")
    # Under ``set -e`` each of these must be a command of its own: a list with ``&&`` goes on after a failure.
    return f"mkdir -p {place}; [ ! -L {place} ]; chmod 700 {place}; mv {shlex.quote(path)} {target}"


def rename(old: Path, new: Path) -> bool:
    """Give a file of the Linux system another name. What has that name already goes to the trash.

    The copy stays as it is until the next :func:`view`, so one look is enough for many names.

    Args:
        old: The file, as a path in the copy.
        new: Its new path in the copy.

    Returns:
        False when the file is not there.

    Raises:
        OSError: The file keeps its name.
    """
    before, after = name(old), name(new)
    first, second = shlex.quote(before), shlex.quote(after)
    script = (
        f"set -e\n[ -f {first} ] || exit 0\n"
        f"if [ -e {second} ] || [ -L {second} ]; then {_trash_line(after)}; fi\nmv {first} {second}\necho done\n"
    )
    with _LOCK:
        _Copy.until = 0.0
        return _ask(script, _CHANGE_SECONDS).strip() == b"done"


def remove(paths: Iterable[Path]) -> None:
    """Move files and folders of the Linux system to the trash. A link goes, and what it leads to stays.

    Args:
        paths: The paths in the copy.

    Raises:
        OSError: One is still there.
    """
    lines = ["set -e"]
    for path in dict.fromkeys(name(path) for path in paths):
        quoted = shlex.quote(path)
        lines.append(f"if [ -L {quoted} ]; then rm {quoted}; elif [ -e {quoted} ]; then {_trash_line(path)}; fi")
    _change("\n".join([*lines, ""]))


def write(path: Path, before: bytes | None, text: str) -> None:
    """Replace a settings file of the Linux system in one step.

    Args:
        path: The file, as a path in the copy.
        before: What it held when the caller read it; ``None`` for a new file.
        text: The new content.

    Raises:
        OSError: The file cannot change, or a CLI changed it in the meantime.
    """
    target = shlex.quote(name(path))
    lines = ["set -e", "umask 077", f"p={target}"]
    if before is None:
        lines += ['mkdir -p "$(dirname "$p")"', '[ ! -e "$p" ]', '[ ! -L "$p" ]']
    else:
        # A file that is a link stays one: its real file changes.
        lines += ['p=$(readlink -f "$p")', f'printf %s {shlex.quote(before.decode())} | cmp -s - "$p"']
    lines += [
        f'd="$p.{uuid.uuid4().hex}"',
        "trap 'rm -f \"$d\"' EXIT",
        'if [ -e "$p" ]; then cp -p "$p" "$d"; fi',
        f'printf %s {shlex.quote(text)} > "$d"',
        'mv -f "$d" "$p"',
        "",
    ]
    _change("\n".join(lines))


def run(command: list[str], seconds: float) -> int:
    """Run a command of a CLI in the home folder of the Linux system, with no shell of the user and no input.

    Args:
        command: The program and its arguments.
        seconds: The most seconds it may take. The Linux system ends it then, with what it started.

    Returns:
        The exit code. What it wrote is gone, because that can hold a token.

    Raises:
        OSError: It did not start or took too long.
    """
    names = [*_FOLDERS, "SHELL"]
    words = [
        "env",
        *(word for one in names for word in ("-u", one)),
        *(f"{key}={value}" for key, value in variables().items()),
        "GIT_TERMINAL_PROMPT=0",
        *command,
    ]
    # ``timeout`` runs the command in its own group and ends the group. The end of ``wsl.exe`` alone would not.
    script = (
        f"cd {shlex.quote(settings.engine_wsl_home)} || exit 1\nset -- {shlex.join(words)}\n"
        f'if command -v timeout >/dev/null; then set -- timeout -k 5 {int(seconds)} "$@"; fi\n'
        '"$@" </dev/null >/dev/null 2>&1\necho $?\n'
    )
    answer = _change(script, seconds + 15)
    code = int(answer) if answer.strip().isdigit() else 126
    # 124 and 137: ``timeout`` ended it. 126 and 127: it did not start.
    if code in (124, 126, 127, 137):
        raise OSError(f"The command ended with code {code}.")
    return code
