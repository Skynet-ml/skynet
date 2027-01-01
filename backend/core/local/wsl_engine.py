"""Reach the local chat engine that runs in a Linux system of WSL, in place of an engine on Windows.

The desktop app puts the engine in the Linux system and names it in the ``SKYNET_ENGINE_WSL_*`` variables. The folders
of the chats are then Linux paths, which Windows cannot resolve. So each question about such a path goes to the Linux
system itself. No answer counts as a refusal.
"""

from __future__ import annotations

import json
import logging
import ntpath
import os
import shlex
import subprocess
from pathlib import Path
from typing import IO, Any

from ..config import settings
from ..platform_compat import new_group_kwargs

logger = logging.getLogger(__name__)

# The same name as WSL_FAILED_FILE in desktop/src/main/wsl-engine.ts. The app then starts again on Windows.
FAILED_FILE = "wsl-engine-failed.json"
# A Linux system that sleeps needs some seconds for its first answer.
_SECONDS = 20.0
# The copy of the chats can be large.
_BACKUP_SECONDS = 600.0
# Each of these makes a path that Windows or the line-based answers would read in another way.
_UNSAFE = frozenset("\0\r\n\\")
# Windows names the folders of each Linux system below both of these hosts.
HOSTS = ("wsl$", "wsl.localhost")

# The same rules as isManagedWindows in desktop/src/main/wsl-engine.ts, which checks before the first start.
_POLICY_FILE = r"C:\Program Files\T3Code\policy.json"
_POLICIES = r"HKEY_LOCAL_MACHINE\SOFTWARE\Policies"
_REGISTRY = ntpath.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "reg.exe")
_REGISTRY_SECONDS = 8.0


def is_on() -> bool:
    """Tell whether the engine runs in a Linux system.

    Returns:
        True when the desktop app chose WSL for this start.
    """
    return bool(settings.engine_wsl_distro)


def command() -> list[str]:
    """Name the program that starts the engine in the Linux system.

    Returns:
        The program and its arguments. The end of its stdin stops the engine, as on Windows.
    """
    root = settings.engine_wsl_root
    return [
        settings.engine_wsl_exe,
        "-d",
        settings.engine_wsl_distro,
        "--cd",
        "~",
        "--exec",
        "env",
        # As in T3: an older ``wsl.exe`` sets it to this program, and the engine must read the account's own shell.
        "-u",
        "SHELL",
        f"PATH={settings.engine_wsl_path}",
        f"{root}/node",
        f"{root}/engine.mjs",
    ]


def shell_command() -> list[str]:
    """Name the program that opens the account's own shell in the Linux system.

    Returns:
        The program and its arguments. The shell starts in the home folder.
    """
    return [settings.engine_wsl_exe, "-d", settings.engine_wsl_distro, "--cd", "~"]


def t3_options() -> dict[str, Any]:
    """Name the files of the engine in the Linux system.

    Returns:
        The ``t3`` settings of the engine, without ``env``.
    """
    root = settings.engine_wsl_root
    return {
        "entry": f"{root}/t3/dist/bin.mjs",
        "baseDir": settings.engine_wsl_data,
        "nodePath": f"{root}/node",
    }


def _registry_lines(*query: str) -> list[str]:
    """Read keys of the Windows registry.

    Args:
        *query: The key, and the options of ``reg.exe query``.

    Returns:
        The lines of the answer, in lower case.
    """
    answer = subprocess.run(
        [_REGISTRY, "query", *query, "/reg:64"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_REGISTRY_SECONDS,
        check=True,
        **new_group_kwargs(),
    ).stdout.decode("latin-1")
    return [line.strip().lower() for line in answer.splitlines() if line.strip()]


def is_managed() -> bool:
    """Tell whether a T3 policy of Windows applies to this computer.

    The engine in the Linux system cannot read it, so it must not run there.

    Returns:
        True also when Windows does not show whether there is a policy.
    """
    try:
        os.lstat(_POLICY_FILE)
        return True
    except FileNotFoundError:
        pass
    except OSError:
        return True
    try:
        key = _POLICIES
        for name in ("T3Tools", "T3Code"):
            children = _registry_lines(key)
            key = f"{key}\\{name}"
            if key.lower() not in children:
                return False
        # Group Policy can leave these keys empty. Each other line is a value or an unknown key.
        empty = {name.lower() for name in (key, f"{key}\\Clients", f"{key}\\AllowedDrivers")}
        return not empty.issuperset(_registry_lines(key, "/s"))
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("Windows did not show its policies: %s", type(error).__name__)
        return True


def report_failure() -> None:
    """Tell the desktop app that the engine does not start in the Linux system."""
    if not settings.local_state_dir:
        return
    try:
        (Path(settings.local_state_dir) / FAILED_FILE).write_text(
            json.dumps({"distro": settings.engine_wsl_distro}), encoding="utf-8"
        )
    except OSError as error:
        logger.warning("The app did not get the failure of the engine in WSL: %s", type(error).__name__)


def script_command() -> list[str]:
    """Name the program that runs a script from its stdin in the Linux system.

    Returns:
        The program and its arguments. ``wsl.exe`` changes the quotes in its arguments, and stdin keeps them.
    """
    return [settings.engine_wsl_exe, "-d", settings.engine_wsl_distro, "--exec", "sh", "-s"]


def _run(script: str, seconds: float | None = None, into: IO[bytes] | None = None) -> bytes | None:
    """Run a script in the Linux system.

    Args:
        script: The script.
        seconds: How long it may take; the time of a short question by default.
        into: A file of this computer that gets a large answer.

    Returns:
        What it wrote, empty with ``into``, or ``None`` when it or WSL failed.
    """
    try:
        done = subprocess.run(
            script_command(),
            input=script.encode(),
            stdout=into or subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=seconds or _SECONDS,
            check=False,
            **new_group_kwargs(),
        )
        return (done.stdout or b"") if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logger.warning("The Linux system did not answer: %s", type(error).__name__)
        return None


def _ask(script: str) -> list[str] | None:
    """Run a script in the Linux system that answers in lines.

    Args:
        script: The script.

    Returns:
        The lines of its answer, or ``None`` when it or WSL failed, or when the answer is not text.
    """
    answer = _run(script)
    try:
        return None if answer is None else answer.decode().splitlines()
    except UnicodeDecodeError:
        return None


def is_plain(path: str) -> bool:
    """Tell whether a path is an absolute Linux path that keeps its meaning on the way.

    Args:
        path: The path.

    Returns:
        False also for a Windows path.
    """
    return path.startswith("/") and not _UNSAFE.intersection(path)


def real_path(path: str) -> str | None:
    """Follow the links of a path in the Linux system.

    Args:
        path: The path from the page.

    Returns:
        The real path, or ``None`` when nothing is there, or when the Linux system does not answer.
    """
    if not is_plain(path):
        return None
    lines = _ask(f'set -e\np={shlex.quote(path)}\n[ -e "$p" ]\nreadlink -f -- "$p"\n')
    # A name with a line end gives more than one line.
    return lines[0] if lines is not None and len(lines) == 1 and is_plain(lines[0]) else None


def expand(text: str) -> str:
    """Expand ``~`` in a path of the Linux system that the user typed.

    Args:
        text: The path.

    Returns:
        The path, with the home folder there in place of ``~``.
    """
    text = text.strip()
    return settings.engine_wsl_home + text[1:] if text == "~" or text.startswith("~/") else text


def can_run(command: str) -> bool:
    """Tell whether the engine can start a program in the Linux system.

    Args:
        command: An absolute path, or a name on the search path of the engine.

    Returns:
        False also when the Linux system does not answer.
    """
    if not is_plain(command) and (not command or "/" in command or _UNSAFE.intersection(command)):
        return False
    script = (
        f"p={shlex.quote(command)}\nPATH={shlex.quote(settings.engine_wsl_path)}\n"
        'case $p in /*) [ -f "$p" ] && [ -x "$p" ]; exit;; esac\n'
        'IFS=:\nset -f\nfor d in $PATH; do [ -f "$d/$p" ] && [ -x "$d/$p" ] && exit 0; done\nexit 1\n'
    )
    return _run(script) is not None


def windows_name(path: str) -> str:
    """Name a Linux path as Windows does.

    Args:
        path: A path from :func:`real_path`.

    Returns:
        The path below ``\\\\wsl.localhost``.
    """
    return f"\\\\wsl.localhost\\{settings.engine_wsl_distro}" + path.replace("/", "\\")


def is_windows_name(path: str) -> bool:
    """Tell whether a path is the name that Windows gives to a folder of a Linux system.

    Args:
        path: The path.

    Returns:
        True for each Linux system, also with an unsafe rest.
    """
    parts = path.replace("/", "\\").split("\\")
    return len(parts) > 2 and parts[:2] == ["", ""] and parts[2].casefold() in HOSTS


def linux_path(path: str) -> str | None:
    """Translate the path of a folder to the Linux system that runs the engine, without a look at the disk.

    Args:
        path: A Linux path, or the name that Windows gives to a folder of that system.

    Returns:
        The Linux path. ``None`` when the engine runs on Windows, when the folder is in another system, and for a path
        with a part that can lead somewhere else.
    """
    if not is_on():
        return None
    if is_windows_name(path):
        distro, *parts = path.replace("/", "\\").removesuffix("\\").split("\\")[3:] or [""]
        if distro.casefold() != settings.engine_wsl_distro.casefold():
            return None
    elif path.startswith("/"):
        parts = path.removesuffix("/").split("/")[1:]
    else:
        return None
    if not parts or any(part in {"", ".", ".."} or _UNSAFE.intersection(part) for part in parts):
        return None
    return "/" + "/".join(parts)


def project_key(path: str | os.PathLike[str]) -> str:
    """Name a project in a file of settings that Skynet keeps on Windows.

    A Linux path alone is not enough there: Windows reads ``/home/app`` as a folder of its own disk, and each Linux
    system has its own ``/home/app``.

    Args:
        path: The project folder, after the check that the user picked it.

    Returns:
        The real path, as Windows names it for a folder of the Linux system.
    """
    text = os.fspath(path)
    return windows_name(text) if is_on() and is_plain(text) else os.path.realpath(text)


def read_file(folder: str, name: str, max_bytes: int) -> bytes | None:
    """Read a small file directly in a folder of the Linux system.

    Args:
        folder: A real path from :func:`real_path`.
        name: The name of the file, without a folder.
        max_bytes: The most bytes to read.

    Returns:
        The bytes, or ``None`` when there is no such file or it is a link.
    """
    file = shlex.quote(f"{folder}/{name}")
    return _run(f"set -e\n[ -f {file} ]\n[ ! -L {file} ]\nhead -c {max_bytes} < {file}\n")


def read_json(file: str) -> dict[str, Any]:
    """Read a JSON object of Skynet in the Linux system.

    Args:
        file: The Linux path.

    Returns:
        The object; empty when the file is missing or damaged.

    Raises:
        OSError: The Linux system did not answer, so nobody knows what the file holds.
    """
    name = shlex.quote(file)
    text = _run(f"set -e\n[ -e {name} ] || exit 0\ncat < {name}\n")
    if text is None:
        raise OSError("The Linux system did not read the file.")
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def write_json(file: str, value: dict[str, Any]) -> None:
    """Write a JSON object of Skynet in the Linux system in one step, so that a crash leaves no half file.

    Args:
        file: The Linux path, in a folder that is there.
        value: The object.

    Raises:
        OSError: The Linux system did not write it.
    """
    part, name = shlex.quote(f"{file}.tmp"), shlex.quote(file)
    if (
        _run(f"set -e\numask 077\nprintf %s {shlex.quote(json.dumps(value))} > {part}\nmv -f -- {part} {name}\n")
        is None
    ):
        raise OSError("The Linux system did not write the file.")


def back_up(folder: str, backup: str, leave_out: set[str], *, replace: bool) -> None:
    """Copy a folder of Skynet in the Linux system in place of the copy from before, and make the folder if it is missing.

    Args:
        folder: The Linux path.
        backup: The Linux path of the copy.
        leave_out: The names at the top of the folder that the copy does not need.
        replace: False keeps a copy that is there.

    Raises:
        OSError: The Linux system did not make the copy.
    """
    source, copy, part = (shlex.quote(path) for path in (folder, backup, f"{backup}.tmp"))
    names = " ".join(f"! -name {shlex.quote(name)}" for name in sorted(leave_out))
    script = (
        f"set -e\numask 077\nmkdir -p -- {source}\n"
        f'[ -n "$(ls -A -- {source})" ] || exit 0\n'
        + ("" if replace else f"[ ! -e {copy} ] || exit 0\n")
        + f"rm -rf -- {part}\nmkdir -- {part}\n"
        # With ``+`` a failed copy is a failure of ``find`` too.
        # ``-H``: the user can keep the folder on another disk, with a link in its place.
        f"find -H {source} -mindepth 1 -maxdepth 1 {names} "
        f'-exec sh -c \'to=$1; shift; cp -a -- "$@" "$to/"\' sh {part} {{}} +\n'
        f"rm -rf -- {copy}\nmv -- {part} {copy}\n"
    )
    if _run(script, _BACKUP_SECONDS) is None:
        raise OSError("The Linux system did not copy the folder.")


def worktrees(path: str) -> list[str]:
    """List the checkouts of the repository that holds a folder or a file, by Git's own list.

    Args:
        path: A real path from :func:`real_path`.

    Returns:
        The real paths, with the main checkout first. Empty when Git has no list, or when a path in it is not plain:
        then no answer is safer than a wrong order.
    """
    lines = _ask(
        f'set -e\np={shlex.quote(path)}\n[ -d "$p" ] || p=$(dirname -- "$p")\ncd -- "$p"\n'
        # Git runs in the repository's own folder, so that a folder cannot name itself a worktree of it.
        'cd -- "$(git rev-parse --git-common-dir)"\n'
        "git worktree list --porcelain | sed -n 's/^worktree //p' | while IFS= read -r p; do readlink -f -- \"$p\"; done\n"
    )
    return lines if lines is not None and all(map(is_plain, lines)) else []


def scratch(chat_id: str) -> str:
    """Name the folder of a chat without a project.

    Args:
        chat_id: The chat.

    Returns:
        The Linux path.
    """
    # desktop/src/main/wsl-engine.ts makes this folder and opens it to the chats.
    return f"{settings.engine_wsl_data}/scratch/{chat_id}"


def make_scratch(chat_id: str) -> str:
    """Make the folder of a chat without a project.

    Args:
        chat_id: The chat.

    Returns:
        The Linux path.

    Raises:
        OSError: The Linux system did not make the folder.
    """
    folder = scratch(chat_id)
    if "/" in chat_id or chat_id in {"", ".", ".."} or not is_plain(folder):
        raise OSError("The chat has no usable id for its folder.")
    if _ask(f"mkdir -p -- {shlex.quote(folder)}\n") is None:
        raise OSError("The Linux system did not make the folder of the chat.")
    return folder


def make_account_folder(provider: str, account_id: str) -> str:
    """Make the private folder that holds the sign-in of an added account, or check the one that is there.

    Args:
        provider: The name of the provider's folder.
        account_id: The added account.

    Returns:
        The Linux path.

    Raises:
        OSError: The Linux system did not answer, or one of Skynet's folders is a link.
    """
    home, parts = settings.engine_wsl_home, [".skynet", "cli-accounts", provider, account_id]
    folder = "/".join([home, *parts])
    if not is_plain(folder) or any("/" in part or part in {"", ".", ".."} for part in parts):
        raise OSError("The account has no usable id for its folder.")
    script = (
        f"set -e\numask 077\ncd -- {shlex.quote(home)}\n"
        f"for part in {shlex.join(parts)}; do\n"
        '[ ! -L "$part" ]\n[ -d "$part" ] || mkdir -- "$part"\ncd -- "$part"\n'
        # The first folder is not only for accounts.
        '[ "$part" = .skynet ] || chmod 700 .\ndone\n'
    )
    if _ask(script) is None:
        raise OSError("The Linux system did not make the folder of the account.")
    return folder
