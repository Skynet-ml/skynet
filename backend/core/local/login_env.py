"""Read T3 Code's fixed list of variables from the user's login shell, for the user's CLIs.

The Mac app starts from the Dock, without the PATH and the few settings that the user's shell profile sets. This is
T3 Code's logic for them (MIT, ``DesktopShellEnvironment.ts`` and ``os-jank.ts``): the same names, the same rule for
each name, and the same order of shells and timeouts. No other variable leaves this module, so a CLI's own key comes
only from its settings. T3 also keeps the result in a file; here the values stay in memory and never go to a log.

The shell starts with only the variables that the caller gives, as this process's own environment holds Skynet's keys.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path

from core.platform_compat import kill_tree, new_group_kwargs

try:
    import pwd
except ImportError:  # Windows, where no read starts.
    pwd = None

logger = logging.getLogger(__name__)

_LOCALE = ("LANG", "LC_ALL", "LC_CTYPE")
_ANDROID = ("ANDROID_HOME", "ANDROID_SDK_ROOT")
_SHELL_WINS = (
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_DESKTOP",
    "XDG_SESSION_TYPE",
    # It describes the shell's PATH. With another one, ``mise x`` can build a PATH that calls itself.
    "__MISE_DIFF",
)
_ONLY_WHEN_MISSING = (
    "SSH_AUTH_SOCK",
    "DISPLAY",
    "HOMEBREW_PREFIX",
    "HOMEBREW_CELLAR",
    "HOMEBREW_REPOSITORY",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_RUNTIME_DIR",
    "WAYLAND_DISPLAY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "JAVA_HOME",
    "PNPM_HOME",
    "AZURE_CONFIG_DIR",
    "GH_CONFIG_DIR",
    "GLAB_CONFIG_DIR",
    "DO_NOT_TRACK",
)
_NAMES = frozenset({"PATH", *_LOCALE, *_ANDROID, *_SHELL_WINS, *_ONLY_WHEN_MISSING})
_REFRESH_NAMES = frozenset({"PATH", "__MISE_DIFF", "FNM_MULTISHELL_PATH", "JAVA_HOME"})
# ``__MISE_DIFF`` holds the values of other variables, so this process's own one can hold a key of Skynet.
_INHERITED = _NAMES - {"__MISE_DIFF"}

_ZSH = "/bin/zsh"
_LAUNCHCTL = "/bin/launchctl"
_CLI_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin")
_DEBUG_TRAP_SHELLS = frozenset({"bash", "zsh", "sh", "ksh", "ksh93"})

_SHELL_SECONDS = 5.0
# A profile can be slow only while the Mac starts. One longer wait covers it.
_SLOW_SHELL_SECONDS = 20.0
_LAUNCHCTL_SECONDS = 2.0
_GRACE_SECONDS = 1.0
# Nothing waits for a retry, so it can be longer than pyenv's 60 s wait for its lock.
_RETRIES = 10
_RETRY_DELAY_SECONDS = 30.0
_RETRY_SHELL_SECONDS = 120.0
_RETRY_GRACE_SECONDS = 10.0
_REFRESH_TTL_SECONDS = 10.0
# No turn waits longer than this after the start of the read. It then starts with the inherited variables.
_WAIT_SECONDS = 5.0


class _State:
    """The environment of this process's CLIs.

    Attributes:
        env: The merged variables; the inherited ones until the first read ends.
        done: Set when the first read ended, also after a failure.
        deadline: The monotonic time after which no caller waits.
        refreshing: Held by the one :func:`refresh` that runs.
        refreshed: The monotonic time when the last refresh ended.
    """

    def __init__(self, inherited: dict[str, str]) -> None:
        """Start with the inherited variables.

        Args:
            inherited: What the merge starts from.
        """
        self.env = inherited
        self.done = threading.Event()
        self.deadline = time.monotonic() + _WAIT_SECONDS
        self.refreshing = threading.Lock()
        self.refreshed = float("-inf")


_LOCK = threading.Lock()
_state: _State | None = None


def start(base: Mapping[str, str]) -> None:
    """Start the first read in a thread of its own. A second call does nothing.

    Args:
        base: The environment that the login shell starts with; it must hold no secret of Skynet.
    """
    global _state
    with _LOCK:
        if _state is not None:
            return
        inherited = {**{name: os.environ[name] for name in _INHERITED if name in os.environ}, **base}
        _state = _State(inherited)
        threading.Thread(target=_discover, args=(_state, inherited), name="login-env", daemon=True).start()


def wait() -> None:
    """Wait for a first read that still runs, for a short time. Return at once on an event loop, which must not stop."""
    state = _state
    if state is None or state.done.is_set():
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        state.done.wait(max(0.0, state.deadline - time.monotonic()))


def variables() -> dict[str, str]:
    """Return the merged variables, after :func:`wait`.

    Returns:
        The variables; empty when no read started, as outside the Mac app.
    """
    wait()
    return dict(_state.env) if _state is not None else {}


def refresh() -> None:
    """Read PATH again, so that a CLI installed after the start is found. It blocks; a burst of calls shares one read.

    Only the user's own shell counts, and a failure changes nothing.
    """
    state = _state
    if state is None or not state.done.is_set():
        return
    with state.refreshing:
        if time.monotonic() - state.refreshed < _REFRESH_TTL_SECONDS:
            return
        shell = _shells(state.env)[0]
        found = _read_shell(shell, _REFRESH_NAMES, state.env, _SHELL_SECONDS, _GRACE_SECONDS) or {}
        if found.get("PATH"):
            state.env = _merge_refresh(state.env, found)
        else:
            logger.warning("The login shell gave no PATH. The PATH of the CLIs stays as it is.")
        state.refreshed = time.monotonic()


def _discover(state: _State, inherited: dict[str, str]) -> None:
    """Do the first read, and try again later while the user's own shell gives no PATH.

    Args:
        state: Where the variables go.
        inherited: What each read starts from.
    """
    try:
        state.env, _, settled = _read(inherited, _SLOW_SHELL_SECONDS, _SHELL_SECONDS, _GRACE_SECONDS)
    finally:
        state.done.set()
    for _ in range(_RETRIES):
        if settled:
            return
        logger.warning("The user's login shell gave no PATH. Skynet tries again later.")
        time.sleep(_RETRY_DELAY_SECONDS)
        env, answered, settled = _read(inherited, _RETRY_SHELL_SECONDS, _RETRY_SHELL_SECONDS, _RETRY_GRACE_SECONDS)
        if answered:
            state.env = env


def _read(
    inherited: dict[str, str], first_seconds: float, seconds: float, grace: float
) -> tuple[dict[str, str], bool, bool]:
    """Ask the shells in order until one gives PATH, and merge the answer.

    Args:
        inherited: The environment of the shells, and what the merge starts from.
        first_seconds: The timeout until one shell reached it.
        seconds: The timeout of the shells after that one.
        grace: The time that a shell gets to end after its timeout.

    Returns:
        The merged variables, whether a shell gave PATH, and whether the user's own shell did.
    """
    found: dict[str, str] = {}
    timeout = first_seconds
    for shell in _shells(inherited):
        answer = _read_shell(shell, _NAMES, inherited, timeout, grace)
        if answer is None:
            timeout = seconds
            continue
        found |= answer
        if "PATH" in found:
            return _merge(inherited, found, None), True, shell in _user_shells(inherited)
    path = _run([_LAUNCHCTL, "getenv", "PATH"], inherited, _LAUNCHCTL_SECONDS, _GRACE_SECONDS) or ""
    return _merge(inherited, found, path.strip()), False, False


def _user_shells(env: Mapping[str, str]) -> list[str]:
    """Return the user's own login shells.

    Args:
        env: The environment with ``SHELL``.

    Returns:
        ``SHELL`` and the shell of the user's account, without empty ones.
    """
    account = ""
    if pwd is not None:
        with contextlib.suppress(KeyError):
            account = pwd.getpwuid(os.getuid()).pw_shell
    return [shell for shell in (env.get("SHELL", "").strip(), account.strip()) if shell]


def _shells(env: Mapping[str, str]) -> list[str]:
    """Return the shells to ask, in order: the user's own ones, then zsh.

    Args:
        env: The environment with ``SHELL``.

    Returns:
        The programs, each one time.
    """
    return list(dict.fromkeys([*_user_shells(env), _ZSH]))


def _merge(inherited: Mapping[str, str], found: Mapping[str, str], launchctl_path: str | None) -> dict[str, str]:
    """Add the shell's variables to the inherited ones, with T3's rule for each name.

    Args:
        inherited: The variables that this process has.
        found: The variables of the shell.
        launchctl_path: The PATH of launchd, used when the shell gave none.

    Returns:
        The merged variables.
    """
    env = dict(inherited)
    preferred = found.get("PATH") or launchctl_path or ""
    env["PATH"] = _join(preferred, env.get("PATH", ""), *([] if preferred else _existing_cli_folders(env)))
    env |= {name: found[name] for name in _SHELL_WINS if name in found}
    env |= {name: found[name] for name in _ONLY_WHEN_MISSING if name in found and not env.get(name)}
    # Each group goes together: one name of it can outrank another that the user set.
    if not any(env.get(name, "").strip() for name in _ANDROID):
        env |= {name: value for name in _ANDROID if (value := found.get(name, "").strip())}
    if not any(env.get(name, "").strip() for name in _LOCALE):
        env |= {name: value for name in _LOCALE if _usable_locale(value := found.get(name, "").strip())}
        # Without a locale, ``pbcopy`` reads UTF-8 text as MacRoman.
        if not any(env.get(name, "").strip() for name in _LOCALE):
            env["LC_CTYPE"] = "en_US.UTF-8"
    return env


def _merge_refresh(current: Mapping[str, str], found: Mapping[str, str]) -> dict[str, str]:
    """Put the shell's new PATH before the present one.

    Args:
        current: The present variables.
        found: The variables of the shell, with PATH.

    Returns:
        The merged variables.
    """
    env = dict(current)
    paths = [found["PATH"], env.get("PATH", "")]
    # fnm makes a new folder for each shell. The shell inherits the present PATH, so the old one is in both.
    stale, fresh = env.get("FNM_MULTISHELL_PATH"), found.get("FNM_MULTISHELL_PATH")
    if stale and fresh and stale != fresh:
        paths = [
            ":".join(entry for entry in path.split(":") if entry != stale and not entry.startswith(f"{stale}/"))
            for path in paths
        ]
    env["PATH"] = _join(*paths)
    env |= {name: found[name] for name in ("__MISE_DIFF", "FNM_MULTISHELL_PATH") if name in found}
    if not env.get("JAVA_HOME") and "JAVA_HOME" in found:
        env["JAVA_HOME"] = found["JAVA_HOME"]
    return env


def _join(*paths: str) -> str:
    """Join PATH values. The first place of an entry wins.

    Args:
        *paths: The PATH values.

    Returns:
        One PATH without empty and double entries.
    """
    return ":".join(dict.fromkeys(entry for path in paths for entry in path.split(":") if entry))


def _existing_cli_folders(env: Mapping[str, str]) -> Iterable[str]:
    """Return the usual folders of command-line tools that exist.

    Args:
        env: The environment with ``HOME``.

    Returns:
        The folders.
    """
    home = env.get("HOME", "").strip()
    return [folder for folder in (*_CLI_FOLDERS, *([f"{home}/.local/bin"] if home else [])) if Path(folder).is_dir()]


def _usable_locale(value: str) -> bool:
    """Tell whether a locale is safe: macOS ICU stops an Electron program when the language is too long.

    Args:
        value: The locale, such as ``en_US.UTF-8``.

    Returns:
        Whether it has a value and a language of 11 bytes or less.
    """
    language = re.match(r"(?:[ix][_-])?[^_.@-]*", value, re.IGNORECASE)
    return bool(value) and language is not None and len(language[0].encode()) <= 11


def _read_shell(
    shell: str, names: frozenset[str], env: Mapping[str, str], seconds: float, grace: float
) -> dict[str, str] | None:
    """Read variables from one login shell.

    Args:
        shell: The program.
        names: The variables to return.
        env: The whole environment that the shell starts with.
        seconds: The timeout.
        grace: The time that the shell gets to end after the timeout.

    Returns:
        The variables that have a value; empty after a failure, ``None`` after a timeout.
    """
    # A profile can print text of its own, so a marker stands on each side of the variables.
    marker = f"__SKYNET_ENV_{uuid.uuid4().hex}__"
    command = f"printf %s {marker}; /usr/bin/env -0; printf %s {marker}"
    if Path(shell).name in _DEBUG_TRAP_SHELLS:
        # A DEBUG trap of the profile would print between the markers.
        command = f"(trap - DEBUG) 2>/dev/null && trap - DEBUG; {command}"
    # Most users export from ``.zshrc``, which only an interactive shell reads.
    output = _run([shell, "-ilc", command], env, seconds, grace)
    if output is None:
        return None
    parts = output.split(marker)
    records = (record.partition("=") for record in (parts[1] if len(parts) > 2 else "").split("\0"))
    return {name: value for name, _, value in records if name in names and value}


def _run(argv: list[str], env: Mapping[str, str], seconds: float, grace: float) -> str | None:
    """Run a program and return its output.

    Args:
        argv: The program and its arguments.
        env: Its whole environment.
        seconds: The timeout.
        grace: The time that it gets to end after the timeout.

    Returns:
        The output; empty after a failure, ``None`` after a timeout.
    """
    try:
        process = subprocess.Popen(
            argv,
            env=dict(env),
            cwd=env.get("HOME"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **new_group_kwargs(),
        )
    except OSError:
        return ""
    with process:
        try:
            output, _ = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            # The profile gets time to release its locks before the kill.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(grace)
            kill_tree(process)
            return None
    return os.fsdecode(output) if process.returncode == 0 else ""
