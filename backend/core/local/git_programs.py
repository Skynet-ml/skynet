"""Name the programs that Git can start in a repository, and give them one digest each time (SKY-1715).

A person says yes to the programs of a repository one time. A later command compares the digest first, so a hook or a
setting that changed after the yes does not run. The programs have two parts. The user part comes from the settings of
the user and the computer, and all repositories share it. The own part comes from the repository.

The digest covers the hooks folder, the settings that name a program, the files of the repository that such a setting
names, and the files where common hook managers keep their commands. It does not cover what these programs start or read
further, nor a program outside the repository.

A checkout writes files and can start a program in one step. So :func:`replaces_program` compares the new commit first.

This module only reads. :func:`core.local.git_actions.read_programs` gives it the settings.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import unicodedata
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..safe_paths import check_links

_MAX_FILES = 500
_MAX_BYTES = 20 * 1024**2
_USER_SCOPES = frozenset({"system", "global"})
_HOOKS_PATH = "core.hookspath"
# The names of sections and settings are in small letters in the list of Git.
_PROGRAM_SETTINGS = re.compile(
    r"hook\..*"
    r"|filter\..*\.(?:clean|smudge|process)"
    r"|credential\.(?:.*\.)?helper"
    r"|gpg\.(?:.*\.)?program|gpg\.ssh\.defaultkeycommand"
    r"|core\.(?:alternaterefscommand|sshcommand|hookspath)"
    r"|lfs\.(?:customtransfer|extension)\..*|lfs\.(?:.*\.)?standalonetransferagent"
    r"|remote\..*\.(?:uploadpack|receivepack|vcs)"
    r"|trailer\..*\.(?:command|cmd)",
    re.DOTALL,
)
# These start nothing, but the file that they name can hold each other setting.
_INCLUDE_SETTINGS = re.compile(r"include\.path|includeif\..*\.path", re.DOTALL)
_INTERPRETER = re.compile(
    r"(?:python|pypy|py|node|nodejs|sh|bash|zsh|dash|ksh|fish|ruby|perl|php|deno|bun|java|lua|luajit|awk|gawk|mawk|sed"
    r"|pwsh|powershell|rscript|tclsh|tsx|ts-node|uv|julia|groovy|osascript|cmd)[\d.]*(?:\.exe)?",
    re.IGNORECASE,
)
# ``deno run tool.ts``: the script comes after this word.
_RUNNERS = re.compile(r"(?:deno|bun|uv)[\d.]*(?:\.exe)?", re.IGNORECASE)
_WORD_ENDS = re.compile(r"[\s;|&()<>=,'\"`$]+")
# Where common hook managers keep the commands. Their hook is only a small runner.
_MANAGER_FILES = (
    *(".pre-commit-config.yaml", ".pre-commit-config.yml", "prek.toml", ".overcommit.yml", "captainhook.json"),
    *("grumphp.yml", "grumphp.yaml", "grumphp.yml.dist", "grumphp.yaml.dist", ".rusty-hook.toml", "rusty-hook.toml"),
    *("hk.pkl", ".config/hk.pkl", ".huskyrc", "husky.config.js", "husky.config.cjs", ".lintstagedrc"),
    *(
        f"{start}lefthook{local}.{end}"
        for start in ("", ".", ".config/")
        for local in ("", "-local")
        for end in ("yml", "yaml", "toml", "json", "jsonc")
    ),
    *(f".huskyrc.{end}" for end in ("json", "js", "cjs", "yaml", "yml")),
    *(f".lintstagedrc.{end}" for end in ("json", "js", "cjs", "mjs", "ts", "yaml", "yml")),
    *(f"lint-staged.config.{end}" for end in ("js", "cjs", "mjs", "ts")),
)
# The parts of ``package.json`` with commands for hooks. The rest changes too often to ask each time.
_PACKAGE_PARTS = ("husky", "gitHooks", "hooks", "pre-commit", "pre-push", "simple-git-hooks", "lint-staged")
_HOOK_NAMES = frozenset(
    {
        "commit-msg",
        "post-checkout",
        "post-commit",
        "post-index-change",
        "post-merge",
        "pre-commit",
        "pre-merge-commit",
        "pre-push",
        "prepare-commit-msg",
        "reference-transaction",
    }
)


class UnreadableError(Exception):
    """Nobody can tell which programs are there, so none may run."""


@dataclass(frozen=True)
class Programs:
    """The digests of the two parts now. ``None`` is a part with no program. ``names`` is for the person."""

    user: str | None
    own: str | None
    names: tuple[str, ...]


@dataclass(frozen=True)
class Approved:
    """What the person said yes to. The user part can differ between folders, because a setting can name a folder."""

    users: frozenset[str] = frozenset()
    own: str | None = None

    def allows(self, programs: Programs) -> bool:
        """Compare the programs of now with the yes.

        Args:
            programs: The programs.

        Returns:
            Whether each part has no program or is the same.
        """
        user_same = programs.user is None or programs.user in self.users
        return user_same and programs.own in (None, self.own)


@dataclass
class _Part:
    """One part of the programs while it is read."""

    lines: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)

    def digest(self) -> str | None:
        """Return the digest.

        Returns:
            ``None`` when nothing here can run.
        """
        text = "\0".join(self.lines).encode("utf-8", "surrogateescape")
        return hashlib.sha256(text).hexdigest() if self.names else None


class _Reader:
    """Read files with one limit for all of them."""

    def __init__(self) -> None:
        """Start with the whole limit."""
        self._files = _MAX_FILES
        self._bytes = _MAX_BYTES

    def file(self, path: Path) -> str:
        """Describe a file with its target, its right to run and its content.

        Args:
            path: The file. It can be a link.

        Returns:
            The description.

        Raises:
            UnreadableError: It is no regular file, or the files are too many or too large.
            OSError: The disk refuses it.
        """
        check_links(path)
        self._count()
        if path.is_symlink() and not path.exists():
            # It cannot run now, and it gets another description as soon as its target is there.
            return repr(os.path.realpath(path))
        info = path.stat()
        # A read of a pipe would wait forever.
        if not stat.S_ISREG(info.st_mode):
            raise UnreadableError
        with path.open("rb") as source:
            data = source.read(self._bytes + 1)
        self._bytes -= len(data)
        if self._bytes < 0:
            raise UnreadableError
        if path.name == "package.json":
            data = _package_parts(data)
        return repr((os.path.realpath(path), bool(info.st_mode & 0o111), hashlib.sha256(data).hexdigest()))

    def _count(self) -> None:
        """Take one entry from the limit.

        Raises:
            UnreadableError: The entries are too many.
        """
        self._files -= 1
        if self._files < 0:
            raise UnreadableError

    def folder(self, folder: Path, *, samples: bool) -> Iterator[tuple[str, str]]:
        """Describe each file below a folder, also behind links.

        Args:
            folder: The folder. It may be missing or no folder, and then Git finds no hook there.
            samples: Whether files with ``.sample`` count. In a hooks folder, Git starts none of them.

        Yields:
            The path below the folder and its description, in a fixed order.

        Raises:
            UnreadableError: As :meth:`file`.
            OSError: The disk refuses a part of it.
        """
        waiting, seen = [(folder, "")], set()
        while waiting:
            place, prefix = waiting.pop()
            check_links(place)
            try:
                info = place.stat()
            except (FileNotFoundError, NotADirectoryError):
                if prefix:
                    raise UnreadableError from None
                return
            if not stat.S_ISDIR(info.st_mode):
                return
            self._count()
            if (info.st_dev, info.st_ino) in seen:
                continue
            seen.add((info.st_dev, info.st_ino))
            for entry in sorted(place.iterdir()):
                check_links(entry)
                if entry.is_dir():
                    waiting.append((entry, f"{prefix}{entry.name}/"))
                elif samples or not entry.name.endswith(".sample"):
                    yield f"{prefix}{entry.name}", self.file(entry)


def _package_parts(data: bytes) -> bytes:
    """Keep the parts of a ``package.json`` that name commands for hooks.

    Args:
        data: The file.

    Returns:
        These parts, or the whole file when it is no JSON object.
    """
    try:
        found = json.loads(data)
        return json.dumps([found.get(part) for part in _PACKAGE_PARTS], sort_keys=True).encode()
    except (AttributeError, ValueError, RecursionError):
        return data


def _words(key: str, value: str) -> set[str]:
    """Find the words of a setting that can name a file or a folder of the repository.

    A word with a ``/`` can. A plain word is most often a part of another tool, such as ``auth`` in
    ``gh auth git-credential``. It counts only as the script or folder that an interpreter starts.

    Args:
        key: The name of the setting.
        value: Its value.

    Returns:
        The words.
    """
    if _INCLUDE_SETTINGS.fullmatch(key):
        return {value}
    # Git LFS keeps the arguments of a program apart from its name.
    command = f"sh {value}" if key.endswith(".args") else value.removeprefix("!")
    try:
        whole = shlex.split(command)
    except ValueError:
        whole = []
    found = set()
    # The second way also finds the words of a command in quotes.
    for words in (whole, _WORD_ENDS.split(command)):
        waits, runs = False, False
        for word in words:
            name = re.split(r"[\\/]", word)[-1]
            is_interpreter = _INTERPRETER.fullmatch(name) is not None
            is_run = runs and word == "run"
            if "/" in word or (waits and word and not is_interpreter and not word.startswith("-") and not is_run):
                found.add(word)
            # After ``-c`` comes a command, not a file.
            waits = is_interpreter or (waits and (is_run or re.fullmatch(r"-(?!\w*c$).*", word) is not None))
            runs = _RUNNERS.fullmatch(name) is not None or (runs and word.startswith("-"))
    return found


def _named_places(root: Path, key: str, value: str) -> Iterator[Path]:
    """Find the files and folders of the repository that a setting names.

    Args:
        root: The top folder of the repository.
        key: The name of the setting.
        value: Its value.

    Yields:
        The files and folders. A program outside the repository is not one of them, nor is the top folder.
    """
    for word in sorted(_words(key, value)):
        try:
            place = root / os.path.expanduser(word)  # noqa: PTH111
            check_links(place)
            real = Path(os.path.realpath(place))
            if real != root and real.is_relative_to(root) and (place.is_file() or place.is_dir()):
                yield place
        except (OSError, ValueError):
            continue


def _hooks_folder(root: Path, settings: Iterable[tuple[str, str, str]], usual: Path | None) -> tuple[Path | None, bool]:
    """Find the hooks folder that Git uses.

    Args:
        root: The top folder of the repository.
        settings: The scope, name and value of each setting.
        usual: The folder when no setting names one.

    Returns:
        The folder, and whether it belongs to the user part.

    Raises:
        UnreadableError: The setting has a form that only Git can read.
    """
    found = [(scope, value) for scope, key, value in settings if key == _HOOKS_PATH]
    if not found:
        return usual, False
    scope, value = found[-1]
    # Windows gives this name to a device in each folder.
    if value.lower() == os.devnull.lower():
        return None, False
    if not value or value.startswith(("%(", ":(")):
        raise UnreadableError
    folder = root / os.path.expanduser(value)  # noqa: PTH111
    check_links(folder)
    outside = not Path(os.path.realpath(folder)).is_relative_to(root)
    return folder, scope in _USER_SCOPES and outside


def read(
    root: Path, settings: Collection[tuple[str, str, str]], usual_hooks: Path | None, own_values: Collection[object]
) -> Programs:
    """Read the programs of a repository. It starts none.

    Args:
        root: The real path of the top folder.
        settings: The scope, name and value of each setting, in the order of Git.
        usual_hooks: The hooks folder when no setting names one. ``None`` outside a repository.
        own_values: Pairs of a name and a value that Skynet writes itself. They do not count.

    Returns:
        The programs.

    Raises:
        UnreadableError: A part cannot be read, or it is too large.
    """
    user, own, reader = _Part(), _Part(), _Reader()
    try:
        hooks, hooks_of_user = _hooks_folder(root, settings, usual_hooks)
        has_hooks = any(key.startswith("hook.") for _, key, _ in settings)
        if hooks is not None:
            part = user if hooks_of_user else own
            for name, text in reader.folder(hooks, samples=False):
                part.lines += (name, text)
                if "/" not in name and os.access(hooks / name, os.X_OK):
                    part.names.append(name)
                    has_hooks = True
            # Some tools put only a small runner in the hooks folder, and it starts the file above it.
            if hooks != usual_hooks:
                for name in sorted(_HOOK_NAMES):
                    if (above := hooks.parent / name).is_file():
                        part.lines += (f"../{name}", reader.file(above))
        for name in (*_MANAGER_FILES, "package.json") if has_hooks else ():
            if (path := root / name).is_file():
                own.lines += (name, reader.file(path))
                own.names.append(name)
        for scope, key, value in settings:
            # An empty value names no program.
            if not _PROGRAM_SETTINGS.fullmatch(key) or not value.strip() or (key, value) in own_values:
                continue
            part = user if scope in _USER_SCOPES else own
            part.lines += (key, value)
            # The folder alone starts nothing.
            if key == _HOOKS_PATH:
                continue
            part.names.append(key)
            for place in _named_places(root, key, value):
                found = reader.folder(place, samples=True) if place.is_dir() else [("", reader.file(place))]
                own.lines += (key, str(place), *(line for entry in found for line in entry))
                own.names.append(key)
    except (OSError, ValueError) as error:
        raise UnreadableError from error
    return Programs(user.digest(), own.digest(), tuple(dict.fromkeys([*own.names, *user.names])))


def _fold(text: str) -> str:
    """Return one form for names that a disk without letter case reads as one file.

    Args:
        text: A path or a part of it.

    Returns:
        The form to compare.
    """
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def replaces_program(
    root: Path, settings: Iterable[tuple[str, str, str]], changed: Collection[tuple[str, bool]]
) -> bool:
    """Tell whether a commit changes a file that a setting names as a program, or as more settings.

    Git can start it in the same step that writes it. The hooks do not count, because this step runs without them.
    A name in the text of the setting is enough, as :func:`_words` finds it: the file can be new, and only a shell knows its full path.

    Args:
        root: The real path of the top folder.
        settings: The scope, name and value of each setting.
        changed: The path of each file that the commit changes, and whether it is a link before or after.

    Returns:
        Whether the step must not run.
    """
    names, folders, is_named = set(), set(), False
    for _, key, value in settings:
        is_include = _INCLUDE_SETTINGS.fullmatch(key) is not None
        if key == _HOOKS_PATH or key.startswith("hook.") or not (is_include or _PROGRAM_SETTINGS.fullmatch(key)):
            continue
        places = [os.path.realpath(place) for place in _named_places(root, key, value)]
        words = _words(key, value) if value.strip() else set()
        is_named = is_named or is_include or bool(places)
        names |= {_fold(re.split(r"[\\/]", word)[-1]) for word in (*words, *places)}
        for word in (*words, *places):
            place = os.path.normpath(root / word)
            if place.startswith(f"{root}{os.sep}"):
                folders.add(f"{_fold(Path(place).relative_to(root).as_posix())}/")
    for path, is_link in changed:
        folded = _fold(path)
        if folded.rpartition("/")[2] in names or folded.startswith(tuple(folders)) or (is_link and is_named):
            return True
    return False
