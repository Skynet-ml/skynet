"""Keep the backend tests away from the vendor CLIs and the browser of the developer's own Mac.

A real CLI that starts in a test's empty home is signed out, and ``agy`` then opens its sign-in page in
the user's browser. Production code finds a CLI on PATH, in the usual install folders and through the login
shell, so an empty HOME or a short PATH alone does not hide it.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .. import claude_code

# Pi is not in the list: tests run the pinned real Pi against a local fake model (SKY-1437).
VENDOR_CLIS = frozenset(
    {
        "agy",
        "claude",
        "codex",
        "copilot",
        "cursor-agent",
        "fx",
        "gemini",
        "grok",
        "kiro-cli",
        "muse",
        "opencode",
    }
)
_BROWSER_OPENERS = frozenset({"open", "xdg-open", "osascript"})
# A fake CLI is a file that a test wrote, and tests write only to the temporary folder.
_FAKE_ROOTS = tuple({os.path.realpath(root) for root in (tempfile.gettempdir(), "/tmp")})

# Tests replace ``shutil.which``, and the guard must still see the real answer.
_which = shutil.which

# What the guard stopped since the last test ended; callers can swallow the error, so the test fails on this.
blocked: list[str] = []


class RealProgramError(RuntimeError):
    """A test tried to start a real vendor CLI or a browser."""


def _is_fake(path: str) -> bool:
    """Tell whether a program is a test's own file.

    Args:
        path: The program's absolute path.

    Returns:
        Whether it is in the temporary folder, with links resolved.
    """
    real = Path(os.path.realpath(path))
    return any(real.is_relative_to(root) for root in _FAKE_ROOTS)


def real_program(executable: Any, args: Any, env: Any) -> str | None:
    """Find the real vendor CLI or browser opener that a command would start.

    Args:
        executable: The program that ``subprocess`` starts.
        args: The command, whose first item can be a wrapper such as ``env``.
        env: The child's environment, or ``None`` for this process's own.

    Returns:
        The program's path, or ``None`` when the command starts none.
    """
    words = [args] if isinstance(args, str | bytes | os.PathLike) else list(args or [])
    program = os.fsdecode(executable or (words[0] if words else ""))
    # Python's own webbrowser module opens a page with "sh -c osascript".
    if len(words) > 2 and words[1] in ("-c", "-lc") and (script := os.fsdecode(words[2]).split()):
        program = script[0]
    if os.sep not in program:
        program = _which(program, path=(env or os.environ).get("PATH")) or ""
    if Path(program).name in _BROWSER_OPENERS and not _is_fake(program):
        return program
    for path in [program, *(os.fsdecode(word) for word in words[1:])]:
        if Path(path).name in VENDOR_CLIS and Path(path).is_absolute() and not (_is_fake(path) or Path(path).is_dir()):
            return path
    return None


def _asks_login_shell(args: Any) -> bool:
    """Tell whether a command is ``find_cli``'s search for a program in the user's login shell.

    The answer holds for each name, also a fake one: a login shell reads the developer's profile,
    which costs CPU time in each chat turn of a test and can give a different result on each computer.

    Args:
        args: The command.

    Returns:
        Whether it is that search.
    """
    return isinstance(args, list) and len(args) == 3 and args[1] == "-lc" and str(args[2]).startswith("command -v ")


def _refuse(event: str, args: tuple[Any, ...]) -> None:
    """Stop a real CLI or a browser before its process starts.

    Args:
        event: Python's audit event.
        args: The event's arguments.

    Raises:
        FileNotFoundError: For the login shell's search, so that the CLI counts as not installed.
        RealProgramError: For a real CLI or a browser.
    """
    if event != "subprocess.Popen":
        return
    executable, command, _cwd, env = args
    if _asks_login_shell(command):
        raise FileNotFoundError("a test does not search the login shell for a CLI")
    if found := real_program(executable, command, env):
        blocked.append(found)
        raise RealProgramError(f"a test must not start {found}; use a fake CLI in tmp_path")


def path_without_clis(folders: Iterable[str]) -> str:
    """Build a PATH that has every program of the folders but the real vendor CLIs.

    Args:
        folders: The folders of the PATH.

    Returns:
        The PATH. A folder with a real vendor CLI becomes a folder of links to its other programs.
    """
    kept: list[str] = []
    for folder in folders:
        if not any(os.path.lexists(Path(folder) / name) and not _is_fake(folder) for name in VENDOR_CLIS):
            kept.append(folder)
            continue
        links = Path(tempfile.mkdtemp(prefix="skynet-test-path-"))
        atexit.register(shutil.rmtree, links, ignore_errors=True)
        for program in Path(folder).iterdir():
            if program.name not in VENDOR_CLIS:
                (links / program.name).symlink_to(program)
        kept.append(str(links))
    return os.pathsep.join(kept)


def install() -> None:
    """Hide the real CLIs from this test process and its children, and refuse to start one."""
    # The install folders of claude_code come after PATH, and /opt/homebrew/bin can hold real CLIs.
    claude_code._EXTRA_PATH = ()  # ty: ignore[invalid-assignment]
    os.environ["PATH"] = path_without_clis(filter(None, os.environ.get("PATH", "").split(os.pathsep)))
    sys.addaudithook(_refuse)
