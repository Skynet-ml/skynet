"""Name the programs that Git can start in a repository, and give them one digest each time (SKY-1715).

A person says yes to the programs of a repository one time. A later command compares the digest first, so a hook or a
setting that changed after the yes does not run. The programs have two parts. The user part comes from the settings of
the user and the computer, and all repositories share it. The own part comes from the repository.

This module only reads. :func:`core.local.git_actions.read_programs` gives it the settings.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import stat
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
        self._files -= 1
        if path.is_symlink() and not path.exists():
            # It cannot run now, and it gets another description as soon as its target is there.
            return repr(os.path.realpath(path))
        info = path.stat()
        # A read of a pipe would wait forever.
        if self._files < 0 or not stat.S_ISREG(info.st_mode):
            raise UnreadableError
        with path.open("rb") as source:
            data = source.read(self._bytes + 1)
        self._bytes -= len(data)
        if self._bytes < 0:
            raise UnreadableError
        return repr((os.path.realpath(path), bool(info.st_mode & 0o111), hashlib.sha256(data).hexdigest()))

    def folder(self, folder: Path) -> Iterator[tuple[str, str]]:
        """Describe each file below a folder, also behind links.

        Args:
            folder: The folder. It may be missing.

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
                raise UnreadableError
            if (info.st_dev, info.st_ino) in seen:
                continue
            seen.add((info.st_dev, info.st_ino))
            for entry in sorted(place.iterdir()):
                check_links(entry)
                if entry.is_dir():
                    waiting.append((entry, f"{prefix}{entry.name}/"))
                elif not entry.name.endswith(".sample"):
                    yield f"{prefix}{entry.name}", self.file(entry)


def _named_files(root: Path, command: str) -> Iterator[Path]:
    """Find the files of the repository that a command line names.

    Args:
        root: The top folder of the repository.
        command: The value of a setting.

    Yields:
        The files. A program outside the repository is not one of them.
    """
    try:
        words = shlex.split(command.removeprefix("!"))
    except ValueError:
        words = command.split()
    for word in words:
        try:
            place = root / os.path.expanduser(word)  # noqa: PTH111
            check_links(place)
            if place.is_file() and Path(os.path.realpath(place)).is_relative_to(root):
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
        if hooks is not None:
            part = user if hooks_of_user else own
            for name, text in reader.folder(hooks):
                part.lines += (name, text)
                if "/" not in name and os.access(hooks / name, os.X_OK):
                    part.names.append(name)
            # Some tools put only a small runner in the hooks folder, and it starts the file above it.
            if hooks != usual_hooks:
                for name in sorted(_HOOK_NAMES):
                    if (above := hooks.parent / name).is_file():
                        part.lines += (f"../{name}", reader.file(above))
        for scope, key, value in settings:
            # An empty value names no program.
            if not _PROGRAM_SETTINGS.fullmatch(key) or not value or (key, value) in own_values:
                continue
            part = user if scope in _USER_SCOPES else own
            part.lines += (key, value)
            # The folder alone starts nothing.
            if key != _HOOKS_PATH:
                part.names.append(key)
            own_files = [reader.file(path) for path in _named_files(root, value)]
            if own_files:
                own.lines += (key, *own_files)
                own.names.append(key)
    except (OSError, ValueError) as error:
        raise UnreadableError from error
    return Programs(user.digest(), own.digest(), tuple(dict.fromkeys([*own.names, *user.names])))
