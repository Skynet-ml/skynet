"""Find the user's own ``claude`` CLI and build the environment it runs with.

The chat turn itself lives in ``chat_providers.claude``. A chat never reads
the CLI's credentials: the CLI reads its own login from its own home. Only a
local run reads them, in ``cli_session``. Unlike
the usage and sign-in probes, which run each vendor CLI in a VM on its login
folder (SKY-1219), a chat turn runs the host binary, as the user asked.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from core.config import settings
from core.local import cli_settings, login_env
from core.local.cli_probe import cli_env, cli_folder_env, probe_env
from core.platform_compat import IS_WINDOWS

# A GUI app gets launchd's short PATH, which has none of the usual install folders.
_EXTRA_PATH = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
# The install folders of Windows, below a folder variable. A new install is not on the PATH of an app that runs already.
_WINDOWS_PATH = (
    ("USERPROFILE", ".local/bin"),
    ("APPDATA", "npm"),
    ("LOCALAPPDATA", "Programs"),
    ("LOCALAPPDATA", "Programs/OpenAI/Codex/bin"),
    ("LOCALAPPDATA", "Programs/muse"),
    ("LOCALAPPDATA", "agy/bin"),
    ("LOCALAPPDATA", "Microsoft/WinGet/Links"),
)
# What a Windows program needs to start and to find the user's folders. None of them holds a secret.
WINDOWS_ENV_KEYS = (
    "ALLUSERSPROFILE",
    "APPDATA",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432",
    "COMPUTERNAME",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "PUBLIC",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERDOMAIN",
    "USERNAME",
    "USERPROFILE",
    "WINDIR",
)
# Where the user has Git Bash, which Claude Code needs on Windows.
GIT_BASH_KEY = "CLAUDE_CODE_GIT_BASH_PATH"
_MAX_SHIM_BYTES = 64 * 1024
# The last line of an npm or pnpm shim: the program itself, or Node with its flags and a script.
_SHIM_PROGRAM = re.compile(
    r'^[^"\r\n]*"%(?:~dp0|dp0%)\\([^"%\r\n]+\.exe)"[ \t]+%\*[ \t]*\r?$', re.MULTILINE | re.IGNORECASE
)
_SHIM_SCRIPT = re.compile(
    r'(?:"%_prog%"|\bnode(?:\.exe)?"?)((?:[ \t]+--?[\w=.:/-]+)*)[ \t]+"%(?:~dp0|dp0%)\\([^"%\r\n]+)"[ \t]+%\*',
    re.IGNORECASE,
)
_SHIM_NODE = re.compile(r'"_prog=node"', re.IGNORECASE)
_MUSE_LAUNCHER = ".muse-launcher.ps1"
_PROBE_TIMEOUT_SECONDS = 15.0


def search_path() -> str:
    """Return the PATH of the user's CLIs, with the usual CLI install folders added.

    In the Mac app it is the merged PATH of :mod:`core.local.login_env`, elsewhere this process's own.

    Returns:
        A PATH string.
    """
    if IS_WINDOWS:
        extra = [str(_windows_folder(variable) / folder) for variable, folder in _WINDOWS_PATH]
    else:
        extra = [str(Path(folder).expanduser()) for folder in _EXTRA_PATH]
    path = login_env.variables().get("PATH") or os.environ.get("PATH", "")
    return os.pathsep.join([*filter(None, path.split(os.pathsep)), *extra])


def _windows_folder(variable: str) -> Path:
    """Return one of the user's Windows folders.

    Args:
        variable: ``USERPROFILE``, ``APPDATA`` or ``LOCALAPPDATA``.

    Returns:
        The folder of the variable, or its usual place in the home folder.
    """
    usual = {"APPDATA": "AppData/Roaming", "LOCALAPPDATA": "AppData/Local"}
    value = os.environ.get(variable)
    return Path(value) if value else Path.home() / usual.get(variable, "")


def windows_env() -> dict[str, str]:
    """Return what a CLI needs on Windows besides ``cli_env``, which has only what a probe needs.

    Returns:
        The user and system folders and UTF-8 mode for Python tools; nothing on another system.
    """
    if not IS_WINDOWS:
        return {}
    return {**{key: os.environ[key] for key in WINDOWS_ENV_KEYS if key in os.environ}, "PYTHONUTF8": "1"}


def _windows_program(name: str) -> str | None:
    """Find a program in an absolute folder of the search path.

    ``shutil.which`` looks in the current folder first on Windows, and that can be a repository with a program
    of the same name.

    Args:
        name: The program's name with no suffix.

    Returns:
        The ``.exe``, also the one behind a shim, or a shim that :func:`cli_argv` can start. For Node, only an
        ``.exe``: :func:`cli_argv` looks for it here, so a shim of Node could lead back to itself.
    """
    suffixes = (".exe",) if name == "node" else (".exe", ".cmd", ".bat")
    for folder in map(Path, filter(None, search_path().split(os.pathsep))):
        if not folder.is_absolute():
            continue
        for suffix in suffixes:
            path = folder / f"{name}{suffix}"
            if not path.is_file():
                continue
            try:
                argv = cli_argv(str(path))
            except OSError:
                continue
            return argv[0] if len(argv) == 1 else str(path)
    return None


def cli_argv(binary: str) -> list[str]:
    """Return the command that starts a CLI with no shell between.

    npm and pnpm install a ``.cmd`` file on Windows. ``cmd.exe`` runs it, and changes ``%PATH%``, ``&`` and quotes
    in the arguments. So the real target starts in its place.

    The shim formats follow T3 Code (``ClaudeExecutable.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.

    Args:
        binary: The CLI's program or shim.

    Returns:
        ``[binary]``, the program behind a shim, or an interpreter and its script.

    Raises:
        OSError: When a shim does not lead to a known target. It never starts through ``cmd.exe``.
    """
    if not IS_WINDOWS or Path(binary).suffix.lower() not in (".cmd", ".bat"):
        return [binary]
    shim = Path(binary)
    with shim.open("rb") as file:
        text = file.read(_MAX_SHIM_BYTES).decode(errors="replace")
    if found := _SHIM_PROGRAM.search(text):
        return [str(_shim_file(shim, found[1]))]
    if f'"%~dp0{_MUSE_LAUNCHER}" %*' in text:
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
        powershell = str(system / "WindowsPowerShell" / "v1.0" / "powershell.exe")
        launcher = str(_shim_file(shim, _MUSE_LAUNCHER))
        return [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", launcher]
    flags: list[str] = []
    if shim.stem.lower() in ("npm", "npx"):
        # Node's own shim finds its script with a command, so the script is in no line of it.
        script = _shim_file(shim, rf"node_modules\npm\bin\{shim.stem.lower()}-cli.js")
    elif (found := _SHIM_SCRIPT.search(text)) and ("%_prog%" not in found[0].lower() or _SHIM_NODE.search(text)):
        flags, script = found[1].split(), _shim_file(shim, found[2])
    else:
        raise OSError(f"{shim.name} does not name a program that Skynet can start")
    beside = shim.parent / "node.exe"
    node = str(beside) if beside.is_file() else _windows_program("node")
    if node is None:
        raise OSError(f"{shim.name} needs Node.js, which is not installed")
    return [node, *flags, str(script)]


def _shim_file(shim: Path, relative: str) -> Path:
    """Return a file that a shim names.

    Args:
        shim: The shim.
        relative: The path from the shim's folder, with backslashes.

    Returns:
        The file's absolute path.

    Raises:
        OSError: When the file is not there.
    """
    path = Path(os.path.normpath(shim.parent.joinpath(*relative.split("\\"))))
    if not path.is_file():
        raise OSError(f"{shim.name} names a file that is not there")
    return path


def _engine_program(name: str) -> str | None:
    """Find a CLI that the local engine downloaded into its own folder, because the vendor's installer failed.

    Args:
        name: The binary's name.

    Returns:
        The binary's absolute path, or ``None`` when the engine has no copy of it.
    """
    if not settings.engine_data_dir:
        return None
    tools = Path(settings.engine_data_dir) / "tools"
    if name == "codex":
        records, key, program = [tools / "codex" / "active.json"], "version", "bin/codex"
    elif name == "agy":
        records = sorted((tools / "antigravity-acp").glob("*/active.json"))
        key, program = "releaseId", "agy" if IS_WINDOWS else "antigravity"
    else:
        return None
    for record in records:
        try:
            release = json.loads(record.read_text(encoding="utf-8"))[key]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        folder = record.parent / "versions" if name == "agy" else record.parent
        path = folder / str(release) / (f"{program}.exe" if IS_WINDOWS else program)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def find_cli(name: str) -> str | None:
    """Find a host CLI binary.

    The program that the user set for the CLI comes first. Without one, it
    looks on PATH and the usual install folders, then asks the
    user's login shell, which reads the PATH their profile sets. Windows has
    no login shell. A shim found there starts with :func:`cli_argv`. The
    engine's own copy comes last.

    Args:
        name: The binary's name, such as ``claude`` or ``codex``.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
    # Each start of a CLI comes here first and off the event loop, where ``cli_env`` cannot wait for the login shell.
    login_env.wait()
    chosen = cli_settings.program_for(name)
    if chosen:
        return chosen
    if IS_WINDOWS:
        return _windows_program(name) or _engine_program(name)
    found = shutil.which(name, path=search_path())
    if found:
        return found
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        result = subprocess.run(
            [shell, "-lc", f"command -v {name}"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            env=probe_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return _engine_program(name)
    path = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    return path if path.startswith("/") and os.access(path, os.X_OK) else _engine_program(name)


def find_claude() -> str | None:
    """Find the host ``claude`` binary.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
    return find_cli("claude")


def claude_env() -> dict[str, str]:
    """Return the environment a turn's ``claude`` process gets.

    It starts from :func:`cli_env`, so no key or secret of Skynet reaches
    the CLI, and the CLI uses its own sign-in. HOME and ``CLAUDE_CONFIG_DIR``
    stay, because the CLI reads its login from there. The variables from the
    user's CLI settings go below Skynet's own.

    Returns:
        The environment.
    """
    git_bash = os.environ.get(GIT_BASH_KEY) if IS_WINDOWS else None
    return {
        **cli_env(),
        **windows_env(),
        **({GIT_BASH_KEY: git_bash} if git_bash else {}),
        **cli_settings.user_env("claude-code"),
        **cli_folder_env("CLAUDE_CONFIG_DIR"),
        "PATH": search_path(),
        # The app updates the CLI itself, see ``cli_update``.
        "DISABLE_AUTOUPDATER": "1",
    }
