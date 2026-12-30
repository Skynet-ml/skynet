"""Close the user's own CLI in a ``sandbox-exec`` profile while it works for an optimization run.

A local run uses the CLI that the user already has on the Mac. The agent must not read the metric's hidden
files, the original repository, Skynet's own data or another run, because that would let it change its own
score. So the CLI and everything that it starts run under the profile of :func:`turn_profile`, which is based
on ``host_shell.scratch_profile``: every operation that no rule names is denied.

The profile differs from a scratch chat's where a CLI needs more: its own state folders, the Keychain for its
sign-in, programs in the run's folder, and one port on the Mac for the empty MCP server of the turn.

``chat_providers`` start a CLI by its path. :func:`write_launcher` writes a small script that takes that place
and starts the real CLI inside the profile. With no launcher there is no turn.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from core.config import SECRETS_FILE_ENV, app_env, settings
from core.local import cli_settings
from core.local.claude_code import search_path
from core.platform_compat import IS_WINDOWS
from core.service_gateway.agents.host_shell import (
    _ALWAYS_DENIED,
    _EXEC_ROOTS,
    _MACH_SERVICES,
    _NEVER_EXEC,
    _SHARED_ROOTS,
    _SHELL_STARTUP,
    _UNIX_SOCKETS,
    _WRITABLE_DEVICES,
    OWN_TERMINALS,
)
from core.service_gateway.agents.local_command_runner import SANDBOX_EXEC

# In the launcher's folder: the process id of each CLI that the launcher started, one on each line.
PIDS_FILE = "pids"
# In the same folder: the profile. Without it the launcher starts nothing.
PROFILE_FILE = "profile.sb"
_DATA_VOLUME = "/System/Volumes/Data"
_ACP_PREFIX = "acp:"
_READ = "file-read-data file-read-xattr"
# A rule for ``file-write*`` does not replace an earlier rule for one exact operation, whatever the order. So a rule
# that must win names each exact operation that another rule names.
_WRITE = "file-write* file-write-create file-write-unlink"
# Everything about a path, also its size and dates.
_ALL = f"file-read* {_READ} file-read-metadata {_WRITE} process-exec"
# Language tools in the home folder. The agent may read and run them, so it can test its change, but never write them.
_TOOL_FOLDERS = (
    ".local/bin",
    ".local/lib",
    ".local/share/uv",
    ".local/share/mise",
    ".local/share/fnm",
    ".nvm",
    ".npm-global",
    ".bun",
    ".deno/bin",
    ".cargo/bin",
    ".rustup",
    ".pyenv",
    ".rbenv",
    ".asdf",
    ".volta",
    "go/bin",
)
# A sign-in in the Keychain needs these besides the services of a scratch chat.
_KEYCHAIN_SERVICES = (
    "com.apple.SecurityServer",
    "com.apple.securityd",
    "com.apple.securityd.xpc",
)


# The usual names of a sign-in. As prefixes they also cover the temporary and lock files of a token refresh.
_TOKENS = ("auth.json", "auth.v2", "oauth", ".credentials", "credentials", "token", "secrets.json")
# Programs whose first plain word is the script that they run.
_INTERPRETER = re.compile(r"(python|node|ruby|perl|bash|dash|zsh|sh|env)[\d.]*")


@dataclass(frozen=True)
class _State:
    """Where one CLI keeps its files, relative to the home folder, and what a turn may write there.

    The CLI reads its folders. It writes only what is listed here, because a later chat of the user loads or runs the
    other files outside this profile: settings, hooks, MCP servers, skills, plugins, snapshots and programs.
    """

    # The variable that moves the first folder, if the CLI has one.
    variable: str | None = None
    # Where the first folder is inside the folder that the variable names, for a variable that moves the whole home.
    inside: str = ""
    folders: tuple[str, ...] = ()
    # Files beside the folders, read only; a name also covers the files that start with it.
    files: tuple[str, ...] = ()
    # Read only: the user's shared skills.
    shared: tuple[str, ...] = (".agents",)
    # What a turn may write in each folder. A name with ``/`` at its end is a folder; another is the start of a name.
    writes: tuple[str, ...] = ()
    # The user's own chats and what the CLI keeps with them, such as copies of a repository. They can hold the metric.
    # Never read or written here. A ``*`` stands for any part of a file name.
    private: tuple[str, ...] = ()
    # The files in the first folder that name the user's own hook commands.
    hooks: tuple[str, ...] = ()
    # The CLI does not start when it cannot list the home folder and the folders above its work folder. It gets their
    # names, never what is in the files.
    lists: bool = False


# A turn writes to these folders but reads no file there, because an older log or image can be from the user's chats.
_LOGS = ("log/", "logs/", "debug/", "telemetry/", "crashes/", "media_cas/")
# What Antigravity keeps of the chats, in each of its folders.
_ANTIGRAVITY_DATA = ("conversations", "implicit", "brain", "annotations", "conversation_summaries.db*")
# The Antigravity app and its CLI keep the user's chats here, see ``cli_token_usage``. The rest is Gemini CLI's.
_GEMINI_CHATS = (
    *(
        f"{folder}/{name}"
        for folder in ("antigravity", "antigravity-cli")
        for name in (
            *_ANTIGRAVITY_DATA,
            "*_summaries_proto.pb",
            "browser_recordings",
            "chapter_titles",
            "code_tracker",
            "context_state",
            "html_artifacts",
            "persistent_terminals",
            "playground",
            "scratch",
            "cli.log",
            "log",
            "crashes",
            "media_cas",
        )
    ),
    "antigravity-ide",
    "antigravity-backup",
    "antigravity-browser-profile",
    "tmp",
    "history",
)
_STATES: dict[str, _State] = {
    "claude-code": _State(
        variable="CLAUDE_CONFIG_DIR",
        folders=(".claude",),
        files=(".claude.json",),
        writes=(".credentials.json", "debug/", "telemetry/"),
        private=(
            "projects",
            "history.jsonl",
            "file-history",
            "todos",
            "tasks",
            "plans",
            "paste-cache",
            "transcripts",
            "uploads",
            "image-cache",
            "jobs",
            "teams",
            "worktrees",
            "backups",
        ),
        hooks=("settings.json",),
    ),
    "codex-cli": _State(
        variable="CODEX_HOME",
        folders=(".codex",),
        writes=("auth.json", ".credentials.json", "installation_id", "log/", "mcp-oauth-locks/"),
        # The turn has its own databases, see ``cli_run_options``.
        private=(
            "sessions",
            "archived_sessions",
            "history.jsonl",
            "session_index.jsonl",
            "worktrees",
            "attachments",
            "generated_images",
            "shell_snapshots",
            "turn-diff-snapshots",
            "visualizations",
            "process_manager",
            "dictation-history",
            "transcription-history.jsonl",
            "ambient-suggestions",
            "automations",
            "backups",
            "browser",
            "sqlite",
            "*.sqlite*",
            "*codex-global-state.json*",
            "artifact-page-handoffs.json",
            "external_agent_session_imports.json",
        ),
        hooks=("hooks.json", "config.toml"),
    ),
    # agy itself works in the private profile of ``_ANTIGRAVITY_PROFILE``, which links to this folder.
    "antigravity": _State(folders=(".gemini",), private=_GEMINI_CHATS),
    "copilot": _State(
        variable="COPILOT_HOME",
        folders=(".copilot", "Library/Caches/copilot"),
        writes=("logs/",),
        private=("session-state", "history-session-state", "session-store.db*", "command-history-state.json"),
    ),
    "opencode": _State(
        folders=(
            ".config/opencode",
            ".local/share/opencode",
            ".local/state/opencode",
            ".cache/opencode",
            ".opencode",
        ),
        writes=("auth.json", "log/", "locks/"),
        # The turn has its own data folder, see ``cli_run_options``.
        private=("opencode*.db*", "storage", "snapshot", "worktree", "tool-output", "repos", "shell", "pty"),
    ),
    "kiro": _State(
        folders=(".kiro", "Library/Application Support/kiro-cli", ".aws/sso/cache"),
        writes=("data.sqlite3", "run-receipts/", "telemetry-export-drops.lock", "kiro-"),
        private=("sessions",),
    ),
    "pi": _State(
        variable="PI_CODING_AGENT_DIR",
        folders=(".pi/agent", ".pi"),
        writes=("auth.json", "auth.json.lock", "settings.json.lock", "trust.json.lock"),
        private=("sessions",),
    ),
    "muse": _State(
        # Muse has no folder variable of its own. The first folder holds the sign-in, the second one the chats.
        folders=(".config/muse", ".local/share/muse"),
        # Without the user's rules file of Claude Code, which it also follows, it does not start.
        shared=(".agents", ".claude/CLAUDE.md"),
        writes=("auth.json", ".auth.json", ".settings.json.lock", "logs/"),
        private=("sessions",),
        lists=True,
    ),
    "fx": _State(
        variable="FX_HOME",
        folders=(".fx",),
        writes=(
            "auth.json",
            "auth.lock",
            "google-auth.json",
            "google-auth.lock",
            # fx keeps these in files only with ``FX_DISABLE_KEYCHAIN``, as each added account has it.
            "chatgpt-auth.json",
            "grok-auth.json",
            "api-key",
            "gemini-api-key",
            "logs/",
        ),
        private=("sessions",),
        lists=True,
    ),
}
# The private profile that Skynet makes for agy. The user's chats in Skynet use it too.
_ANTIGRAVITY_PROFILE = _State(
    writes=tuple(f"antigravity-acp/{name}" for name in ("antigravity-oauth-token", "log/", "crashes/", "media_cas/")),
    private=tuple(f"antigravity-acp/{name}" for name in _ANTIGRAVITY_DATA),
)


def _agent(*folders: str, variable: str | None = None, inside: str = "") -> _State:
    """Return the state of an ACP agent for which Skynet knows only the folders.

    Args:
        *folders: The folders.
        variable: The variable that moves the first folder.
        inside: Where the first folder is inside the variable's folder.

    Returns:
        The state: a turn writes the sign-in and logs. Chats in ``sessions`` are closed.
    """
    return _State(
        variable=variable,
        inside=inside,
        folders=folders,
        writes=(*_TOKENS, "log/", "logs/"),
        private=("sessions",),
    )


def _xdg(name: str) -> _State:
    """Return the state of an ACP agent that spreads its files over the usual folders of ``~/.config`` and ``~/.local``.

    Args:
        name: The agent's folder name.

    Returns:
        The state.
    """
    return _agent(f".config/{name}", f".local/share/{name}", f".local/state/{name}")


# The registry does not say where an agent keeps its files. Skynet never makes a folder name from an agent's id: an id
# can match Skynet's own folder, a folder of programs or the settings of another program.
_ACP_STATES: dict[str, _State] = {
    "claude-acp": _STATES["claude-code"],
    "claude-code-acp": _STATES["claude-code"],
    "codex-acp": _STATES["codex-cli"],
    "antigravity-acp": _STATES["antigravity"],
    "github-copilot-cli": _STATES["copilot"],
    "opencode": _STATES["opencode"],
    "kiro": _STATES["kiro"],
    "pi-acp": _STATES["pi"],
    "muse-code": _STATES["muse"],
    "amp-acp": _xdg("amp"),
    "auggie": _agent(".augment"),
    "cline": _agent(".cline"),
    "codebuddy-code": _agent(".codebuddy"),
    "cursor": _agent(".cursor", ".config/cursor"),
    "devin": _xdg("devin"),
    "factory-droid": _agent(".factory", variable="FACTORY_HOME_OVERRIDE", inside=".factory"),
    "goose": _xdg("goose"),
    "junie": _agent(".junie"),
    "kilo": _xdg("kilo"),
    "kimi": _agent(".kimi-code", variable="KIMI_CODE_HOME"),
    "mistral-vibe": _agent(".vibe"),
    "qoder": _agent(".qoder"),
    "qwen-code": _agent(".qwen"),
}


class CliSandboxError(Exception):
    """The profile cannot close a CLI, so its turn must not start. The message is for the user."""


def refuse_on_windows() -> None:
    """Stop a CLI step on Windows, where nothing here can protect the run from the CLI.

    Raises:
        CliSandboxError: On Windows.
    """
    if IS_WINDOWS:
        raise CliSandboxError(
            "Optimization steps with a CLI are not available on Windows yet, because Skynet cannot protect the run "
            "from the CLI there."
        )


def _state(provider_id: str) -> _State:
    """Return what Skynet knows about a CLI's files.

    Args:
        provider_id: The chat provider, or ``acp:<agent>``.

    Returns:
        The state; one with no folder for an agent that Skynet does not know.
    """
    if provider_id.startswith(_ACP_PREFIX):
        return _ACP_STATES.get(provider_id.removeprefix(_ACP_PREFIX), _State())
    return _STATES.get(provider_id, _State())


def state_folder(provider_id: str, env: Mapping[str, str]) -> Path | None:
    """Return the CLI's main state folder.

    Args:
        provider_id: The chat provider.
        env: The CLI's environment.

    Returns:
        The folder, or ``None`` when no folder is known.
    """
    state = _state(provider_id)
    chosen = env.get(state.variable) if state.variable else None
    if chosen:
        return Path(chosen).expanduser() / state.inside
    return Path.home() / state.folders[0] if state.folders else None


def keeps_projects(provider_id: str) -> bool:
    """Tell whether a CLI is Claude Code or its adapter, which keep each chat under ``projects``.

    Args:
        provider_id: The chat provider.

    Returns:
        Whether it is.
    """
    return _state(provider_id) is _STATES["claude-code"]


def _names(path: Path | str) -> list[str]:
    """Return every name under which the profile must know a path.

    Seatbelt checks the real path, and macOS also shows the data volume under ``/System/Volumes/Data``.

    Args:
        path: An absolute path.

    Returns:
        The names, escaped for a profile string.

    Raises:
        CliSandboxError: When a control character makes the path unsafe in a profile.
    """
    real = os.path.realpath(path)
    if any(ord(char) < 32 for char in real):
        raise CliSandboxError("A folder name holds a control character, so Skynet cannot protect this step.")
    escaped = real.replace("\\", "\\\\").replace('"', '\\"')
    return [escaped, _DATA_VOLUME + escaped]


def _each(kind: str, paths: Sequence[Path | str]) -> list[str]:
    """Write one profile filter for each name of each path.

    Args:
        kind: ``literal``, ``subpath`` or ``prefix``.
        paths: The absolute paths.

    Returns:
        The filters.
    """
    return [f'({kind} "{name}")' for path in paths for name in _names(path)]


def _filters(kind: str, paths: Sequence[Path | str]) -> str:
    """Join one profile filter for each name of each path.

    Args:
        kind: ``literal``, ``subpath`` or ``prefix``.
        paths: The absolute paths.

    Returns:
        The filters, separated by spaces.
    """
    return " ".join(_each(kind, paths))


def _entries(folder: Path) -> list[Path]:
    """List a folder.

    Args:
        folder: The folder.

    Returns:
        Its entries; none when it is missing or closed.
    """
    try:
        return list(folder.iterdir())
    except OSError:
        return []


def _is_private(state: _State, name: str) -> bool:
    """Tell whether an entry of a CLI's folder holds the user's chats.

    Args:
        state: What Skynet knows about the CLI.
        name: The entry's name, or its path in the CLI's folder.

    Returns:
        Whether it does.
    """
    return any(fnmatchcase(name, pattern) for pattern in state.private)


def _link_targets(state: _State, folders: Sequence[Path]) -> tuple[list[Path], list[Path]]:
    """Find what the links in a CLI's folders point to, since many users keep their setup in another folder.

    Args:
        state: What Skynet knows about the CLI.
        folders: The CLI's folders.

    Returns:
        The targets of the links in these folders and one level below: first those of the setup, then those of the
        user's chats. Never the home folder or one around it.
    """
    home = Path(os.path.realpath(Path.home()))
    found: tuple[dict[Path, None], dict[Path, None]] = ({}, {})
    for top in (entry for folder in folders for entry in _entries(folder)):
        for link in (top, *_entries(top)):
            target = Path(os.path.realpath(link))
            if link.is_symlink() and target.exists() and not home.is_relative_to(target):
                inner = f"{top.name}/{link.name}"
                found[_is_private(state, top.name) or _is_private(state, inner)][target] = None
    return list(found[0]), list(found[1])


def _private_filters(state: _State, folders: Sequence[Path]) -> str:
    """Write the filters for the user's chats in a CLI's folders.

    Args:
        state: What Skynet knows about the CLI.
        folders: The folders.

    Returns:
        The filters, separated by spaces.
    """
    plain = [folder / name for folder in folders for name in state.private if "*" not in name]
    # The folder stays out of the expression, so no character of its name needs an escape there, and a link in its path
    # is followed.
    patterns = [
        f'(require-all {one} (regex #"/{"[^/]*".join(map(re.escape, Path(name).name.split("*")))}$"))'
        for name in state.private
        if "*" in name
        for one in _each("subpath", [folder / Path(name).parent for folder in folders])
    ]
    return " ".join([_filters("subpath", plain), *patterns])


def _state_rules(state: _State, folders: Sequence[Path], extra: Sequence[Path] = ()) -> list[str]:
    """Write the rules of a CLI's state folders.

    Args:
        state: What Skynet knows about the CLI.
        folders: The folders.
        extra: Folders inside them that belong to this turn.

    Returns:
        The rules.
    """
    writes = [folder / name for folder in folders for name in state.writes if name.endswith("/")]
    starts = [folder / name for folder in folders for name in state.writes if not name.endswith("/")]
    logs = [folder / name for folder in folders for name in state.writes if name.endswith(_LOGS)]
    return [
        _rule("allow", f"{_READ} process-exec", _filters("subpath", folders)),
        _rule("allow", _WRITE, _filters("subpath", writes), _filters("prefix", starts)),
        *(f"(deny file-read-data (require-all (vnode-type REGULAR-FILE) {one}))" for one in _each("subpath", logs)),
        # Under another name, a log could be read.
        _rule("deny", "file-write-unlink file-link", _filters("subpath", logs)),
        _rule("deny", _ALL, _private_filters(state, folders), _filters("subpath", _link_targets(state, folders)[1])),
        # A CLI that makes its folders at the start ends with an error when it cannot see that a closed one is there.
        *(
            f"(allow file-read-metadata (require-all (vnode-type DIRECTORY) {one}))"
            for one in _each(
                "literal", [folder / name for folder in folders for name in state.private if "*" not in name]
            )
        ),
        _rule("allow", f"{_READ} file-read-metadata {_WRITE}", _filters("subpath", extra)),
        # The CLI makes the folders around its own when they are missing.
        _rule("allow", "file-read-metadata file-write-create", _filters("literal", [path.parent for path in extra])),
        # A link here could lead a later program of the user to another file. Without the second rule the agent could
        # move a folder away and put its own in its place.
        *(f"(deny file-write-create (require-all (vnode-type SYMLINK) {one}))" for one in _each("subpath", folders)),
        _rule("deny", "file-write-unlink", _filters("literal", [*folders, *writes])),
    ]


def _rule(action: str, operations: str, *filters: str) -> str:
    """Write one profile rule.

    Args:
        action: ``allow`` or ``deny``.
        operations: The operations, separated by spaces.
        *filters: The filters.

    Returns:
        The rule, or an empty line with no filter: a rule with none would match every path.
    """
    joined = " ".join(filter(None, filters))
    return f"({action} {operations} {joined})" if joined else ""


def _install_folder(binary: Path) -> Path:
    """Return the folder that holds a CLI's program files.

    Args:
        binary: The program's real path.

    Returns:
        The npm package's folder, the program's own folder, or the program itself when its folder is too wide.
    """
    parts = binary.parts
    if "node_modules" in parts:
        end = parts.index("node_modules") + (3 if parts[parts.index("node_modules") + 1].startswith("@") else 2)
        return Path(*parts[:end])
    folder = binary.parent.parent if binary.parent.name == "bin" else binary.parent
    home = Path(os.path.realpath(Path.home()))
    if home.is_relative_to(folder) or folder.parent == home or folder == home / ".local":
        return binary
    return folder


def _home_program_folders() -> list[Path]:
    """List the PATH folders in the home folder, but not the home folder itself.

    Returns:
        The folders.
    """
    home = Path(os.path.realpath(Path.home()))
    folders = (Path(os.path.realpath(entry)) for entry in search_path().split(os.pathsep) if entry.startswith("/"))
    return [folder for folder in folders if folder.is_relative_to(home) and folder != home]


def _inside(paths: Sequence[Path], roots: Sequence[Path]) -> list[Path]:
    """Return the paths that are inside one of the roots.

    Args:
        paths: The paths.
        roots: The roots.

    Returns:
        The real paths.
    """
    real = [Path(os.path.realpath(root)) for root in roots]
    found = [Path(os.path.realpath(path)) for path in paths]
    return [path for path in found if any(path != root and path.is_relative_to(root) for root in real)]


def _values(data: Any) -> list[Any]:
    """List what a part of a settings file holds.

    Args:
        data: The part, of any type.

    Returns:
        The values of an object or a list; none for another type.
    """
    return list(data.values()) if isinstance(data, dict) else data if isinstance(data, list) else []


def _hook_words(hook: Mapping[str, Any]) -> list[str]:
    """Split the command of one hook into words.

    Args:
        hook: The hook's settings.

    Returns:
        The words; none for a hook without a command.
    """
    command, args = hook.get("command"), hook.get("args")
    if not isinstance(command, str):
        return []
    if isinstance(args, list):
        return [command, *map(str, args)]
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        return list(lexer)
    except ValueError:
        return []


def _programs(words: Sequence[str]) -> list[Path]:
    """Find the programs and scripts that a shell command starts, but no file that it only names.

    Args:
        words: The command's words.

    Returns:
        The absolute paths.
    """
    home = str(Path.home())
    found: list[Path] = []
    # Whether the next plain word is a program or the script of an interpreter.
    starts = True
    for word in words:
        if word and not word.strip(";&|()"):
            starts = True
        elif starts and not word.startswith("-") and not re.match(r"\w+=", word):
            path = Path(re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/)", lambda _: home, word))
            starts = _INTERPRETER.fullmatch(path.name) is not None
            found += [path] if path.is_absolute() else []
    return found


def _hook_scripts(state: _State, main: Path | None) -> list[Path]:
    """Find the scripts of the user's own hooks, which the CLI starts inside the profile.

    A guard hook that cannot start blocks each prompt. The settings come from the CLI's state folder only: hooks in
    the workspace belong to the code under test, which could name any file.

    Args:
        state: What Skynet knows about the CLI.
        main: The CLI's state folder.

    Returns:
        The real paths of existing files, without the usual names of a sign-in.
    """
    scripts: dict[Path, None] = {}
    for file in [main / name for name in state.hooks] if main else []:
        try:
            text = file.read_text(encoding="utf-8")
            data: Any = tomllib.loads(text) if file.suffix == ".toml" else json.loads(text)
        except (OSError, ValueError):
            continue
        events = data.get("hooks") if isinstance(data, dict) else None
        groups = [group for event in _values(events) for group in _values(event) if isinstance(group, dict)]
        hooks = [hook for group in groups for hook in _values(group.get("hooks")) if isinstance(hook, dict)]
        for path in (path for hook in hooks for path in _programs(_hook_words(hook))):
            real = Path(os.path.realpath(path))
            if real.is_file() and not any(one.name.lower().startswith(_TOKENS) for one in (path, real)):
                scripts[real] = None
    return list(scripts)


def turn_profile(
    provider_id: str,
    binary: Path,
    *,
    workspace: Path,
    temp: Path,
    env: Mapping[str, str],
    port: int,
    transcript: str | None = None,
    session: str | None = None,
    closed: Sequence[Path] = (),
    caches: Sequence[Path] = (),
    marker: str | None = None,
    hooks: bool = False,
    sign_in_folder: Path | None = None,
) -> str:
    """Write the ``sandbox-exec`` profile of one CLI turn. Later rules win.

    So the order is the protection: first everything that the turn may use, then the denials of Skynet's own data, the
    run and the metric, and after them only fixed folders that Skynet itself made for this CLI or this turn.

    Args:
        provider_id: The chat provider.
        binary: The CLI's program.
        workspace: The run's private copy of the files.
        temp: The turn's private temporary folder.
        env: The CLI's environment, which can move its state folder.
        port: The port of the turn's empty MCP server, the only service on the Mac that the CLI may reach.
        transcript: The one folder under Claude Code's ``projects`` that belongs to this turn.
        session: The id of this turn's Claude Code session, whose environment files the CLI may write.
        closed: More folders that stay closed, such as the original repository.
        caches: More private folders of the turn.
        marker: The service name by which ``cli_reaper`` finds the turn's processes.
        hooks: Whether the CLI runs the user's own hooks, so it may read and start their scripts.
        sign_in_folder: The data folder of an added account, for a CLI whose variable names the turn's own folder.

    Returns:
        The profile. Its parameter ``PRIVATE`` is the folder with the provider's own files for this turn.

    Raises:
        CliSandboxError: When the CLI's state folder holds the whole home folder, and always on Windows.
    """
    refuse_on_windows()
    home = Path(os.path.realpath(Path.home()))
    state = _state(provider_id)
    main = state_folder(provider_id, env)
    if main is not None and home.is_relative_to(os.path.realpath(main)):
        raise CliSandboxError("The CLI's settings folder holds your home folder, so Skynet cannot protect this step.")
    folders = [*([main] if main else []), *(home / name for name in state.folders[1:])]
    moved = main is not None and bool(state.variable and env.get(state.variable))
    usual = ""
    if main is not None and moved and os.path.realpath(main) != os.path.realpath(home / state.folders[0]):
        # The usual folder then belongs to another account, so its sign-in and chats stay closed, also when the CLI's
        # program or a folder of PATH is in it. A folder around it would open it.
        first = home / state.folders[0]
        folders = [main, *(folder for folder in folders[1:] if not first.is_relative_to(folder))]
        # A user can link one sign-in into both folders; then it is the sign-in of this account too.
        sign_in = [
            first / name
            for name in state.writes
            if not name.endswith("/") and os.path.realpath(main / name) != os.path.realpath(first / name)
        ]
        usual = " ".join([_private_filters(state, [first]), _filters("prefix", sign_in)])
    mine = [main / "projects" / transcript] if main and transcript else []
    mine += [main / "session-env" / session] if main and session else []
    program = _install_folder(Path(os.path.realpath(binary)))
    tools = [*(home / name for name in _TOOL_FOLDERS), *_home_program_folders(), program]
    named = [Path(value).expanduser() for value in cli_settings.value_for(provider_id, "extraFolders") or []]
    keychain = home / "Library/Keychains"
    secrets = app_env(SECRETS_FILE_ENV)
    skynet = [
        Path(settings.logs_dir).absolute(),
        home / "Library/Application Support/Skynet",
        *([Path(secrets)] if secrets else []),
        *closed,
    ]
    # What Skynet made in its own folder for this CLI. The names are fixed, so no id or variable can choose another.
    account: list[Path] = []
    profile: list[Path] = []
    acp_tools: list[Path] = []
    if settings.local_state_dir:
        root = Path(settings.local_state_dir).absolute()
        skynet.append(root)
        account = _inside([main], [root / "cli-accounts"]) if main else []
        if sign_in_folder:
            account = _inside([sign_in_folder], [root / "cli-accounts"])
            # The usual sign-in then belongs to another account.
            usual = _filters(
                "prefix", [home / f".local/share/opencode/{name}" for name in ("auth.json", "mcp-auth.json")]
            )
        if provider_id == "antigravity":
            added = env.get("GEMINI_HOME")
            profile = _inside([Path(added)], [root / "cli-accounts"]) if added else []
            profile = profile or [root / "chat-providers/antigravity"]
        acp_tools = [root / "chat-providers/acp-tools"] if provider_id.startswith(_ACP_PREFIX) else []
    own = [workspace, temp, *caches]
    never = [*(home / name for name in _ALWAYS_DENIED if name == ".ssh"), *closed]
    # A CLI looks at each folder above a file that it opens.
    above = dict.fromkeys(
        parent for path in (*account, *profile, *acp_tools, *own) for parent in Path(os.path.realpath(path)).parents
    )
    services = " ".join(f'(global-name "{name}")' for name in (*_MACH_SERVICES, *_KEYCHAIN_SERVICES))
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-fork)",
        "(allow file-read*)",
        "(allow file-ioctl)",
        "(allow pseudo-tty)",
        "(allow file-map-executable)",
        "(allow ipc-posix-sem ipc-posix-shm*)",
        "(allow sysctl-read)",
        # These give the arguments and the environment of any process of the user, with the keys in it. macOS obeys
        # this rule only together with the written ``deny process-info*`` below; ``deny default`` is not enough.
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))',
        "(allow system-sched)",
        "(allow system-socket)",
        "(allow network-bind network-inbound (local ip))",
        "(allow network-outbound)",
        '(deny network-outbound (remote ip "localhost:*"))',
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        _rule("deny", _READ, _filters("subpath", [*_SHARED_ROOTS, home])),
        _rule("allow", _READ, _filters("literal", [home / name for name in _SHELL_STARTUP])),
        # The user's git name and ignore rules; they hold no key.
        _rule("allow", _READ, _filters("literal", [home / ".gitconfig"]), _filters("subpath", [home / ".config/git"])),
        _rule(
            "allow",
            _READ,
            _filters(
                "subpath", [*tools, *named, *_link_targets(state, folders)[0], *(home / name for name in state.shared)]
            ),
        ),
        _rule("allow", _READ, "" if moved else _filters("prefix", [home / name for name in state.files])),
        _rule("allow", "process-exec", _filters("subpath", [*_EXEC_ROOTS, *tools])),
        _rule("allow", "file-write*", " ".join(_WRITABLE_DEVICES)),
        # The sign-in: a CLI that renews its token writes it back to the login keychain.
        _rule("allow", _READ, _filters("subpath", [keychain])),
        _rule("allow", _READ, _filters("literal", [home / "Library/Preferences/com.apple.security.plist"])),
        _rule("allow", "file-write*", _filters("prefix", [keychain / "login.keychain-db", keychain / ".fl"])),
        _rule("allow", f"{_READ} process-exec", _filters("literal", _hook_scripts(state, main) if hooks else [])),
        *_state_rules(state, folders, mine),
        # From here on Skynet closes. A rule below opens only a folder that Skynet made.
        _rule("deny", _ALL, _filters("subpath", skynet), usual),
        _rule("allow", "file-read-metadata", _filters("literal", list(above))),
        _rule("allow", f"{_READ} file-read-metadata process-exec", _filters("subpath", [*acp_tools])),
        _rule("allow", "file-read-metadata", _filters("subpath", [*account, *profile])),
        *(_state_rules(state, account, mine) if account else []),
        *(_state_rules(_ANTIGRAVITY_PROFILE, profile) if profile else []),
        _rule("deny", _ALL, _filters("subpath", never)),
        _rule("allow", "file-read-metadata", _filters("literal", list(above))),
        _rule("allow", "file-read-data", _filters("literal", [home, *above] if state.lists else [])),
        _rule("allow", _ALL, _filters("subpath", own)),
        _rule("deny", _ALL, _filters("subpath", _inside(skynet, own))),
        f'(allow {_READ} (subpath (param "PRIVATE")))',
        # A copy of one of these programs would not have its closed name.
        _rule("deny", f"process-exec {_READ}", _filters("literal", _NEVER_EXEC)),
        OWN_TERMINALS,
        f"(allow mach-lookup {services})",
        f'(allow mach-lookup (global-name "{marker}"))' if marker else "",
        "(deny appleevent-send)",
        "(deny lsopen)",
        "(deny network-outbound (remote unix-socket))",
        "(allow network-outbound "
        + " ".join(f'(remote unix-socket (path-literal "{path}"))' for path in _UNIX_SOCKETS)
        + ")",
        "(deny signal)",
        "(allow signal (target same-sandbox))",
        # The last rule on purpose: the kernel opens other ports when a rule comes between this one and the end.
        f'(allow network-outbound (remote ip "localhost:{port}"))',
    ]
    return "\n".join(filter(None, lines)) + "\n"


def write_launcher(
    folder: Path, command: Sequence[str], profile: str, *, turn_word: str = "", extra: Sequence[str] = ()
) -> Path:
    """Write the script that starts the real CLI inside the profile.

    Claude Code and Pi get files that the provider writes to its own ``skynet-*`` folder in ``folder`` after this
    script exists. The script finds that folder in the arguments and opens only it, because the CLI must not
    read the profile and the program beside it.

    The script also adds its process id to ``PIDS_FILE``. ``exec`` keeps that id, so it is the CLI's own.

    Args:
        folder: A folder that the profile closes for the CLI.
        command: The real program, with its interpreter if Skynet chooses one.
        profile: The profile.
        turn_word: The argument that marks the command of a turn; other commands get no ``extra``. Empty: every
            command gets them.
        extra: Arguments that this run adds at the end.

    Returns:
        The script's path.

    Raises:
        CliSandboxError: When this Mac has no ``sandbox-exec``, and always on Windows.
    """
    refuse_on_windows()
    if not SANDBOX_EXEC.is_file():
        raise CliSandboxError("This Mac has no sandbox-exec, so Skynet cannot protect the run from the CLI.")
    rules = folder / PROFILE_FILE
    rules.write_text(profile, encoding="utf-8")
    script = folder / "cli"
    start = f'exec {shlex.quote(str(SANDBOX_EXEC))} -D PRIVATE="$private" -f {shlex.quote(str(rules))} '
    start += shlex.join(command) + ' "$@"'
    here = shlex.quote(str(folder))
    script.write_text(
        "\n".join(
            [
                "#!/bin/sh",
                f"echo $$ >> {shlex.quote(str(folder / PIDS_FILE))} || exit 126",
                "private=/dev/null",
                f"turn={'' if turn_word else '1'}",
                'for word in "$@"; do',
                '  case "$word" in',
                f"    {here}/skynet-claude-*/mcp.json|{here}/skynet-pi-*/*)",
                '      private=$(cd "$(dirname "$word")" && pwd -P) || exit 126 ;;',
                "  esac",
                *([f'  if [ "$word" = {shlex.quote(turn_word)} ]; then turn=1; fi'] if turn_word else []),
                "done",
                *([f'if [ -n "$turn" ]; then {start} {shlex.join(extra)}; fi'] if extra else []),
                start,
                "",
            ]
        ),
        encoding="utf-8",
    )
    script.chmod(0o700)
    return script
