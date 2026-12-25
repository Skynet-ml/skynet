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

import os
import shlex
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from core.config import SECRETS_FILE_ENV, app_env, settings
from core.local import cli_settings
from core.local.claude_code import search_path
from core.service_gateway.agents.host_shell import (
    _ALWAYS_DENIED,
    _EXEC_ROOTS,
    _MACH_SERVICES,
    _NEVER_EXEC,
    _SHARED_ROOTS,
    _SHELL_STARTUP,
    _UNIX_SOCKETS,
    _WRITABLE_DEVICES,
)
from core.service_gateway.agents.local_command_runner import SANDBOX_EXEC

# In the launcher's folder: the process id of each CLI that the launcher started, one on each line.
PIDS_FILE = "pids"
_DATA_VOLUME = "/System/Volumes/Data"
_ACP_PREFIX = "acp:"
_READ = "file-read-data file-read-xattr"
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


@dataclass(frozen=True)
class _State:
    """Where one CLI keeps its sign-in and settings, relative to the home folder."""

    # The variable that moves the first folder, if the CLI has one.
    variable: str | None = None
    folders: tuple[str, ...] = ()
    # Files beside the folders; a name also covers the temporary and lock files that start with it.
    files: tuple[str, ...] = ()
    # Read only: the user's shared skills.
    shared: tuple[str, ...] = (".agents",)
    # In the first folder: what later runs outside this profile or steers the user's own chats. Never written here.
    protected: tuple[str, ...] = ()
    # In the first folder: the user's own chats, which can hold the metric. Never read or written here.
    private: tuple[str, ...] = ()


_STATES: dict[str, _State] = {
    "claude-code": _State(
        variable="CLAUDE_CONFIG_DIR",
        folders=(".claude",),
        files=(".claude.json",),
        protected=(
            "settings.json",
            "settings.local.json",
            "CLAUDE.md",
            "rules",
            "skills",
            "commands",
            "agents",
            "hooks",
            "plugins",
        ),
        private=("projects", "history.jsonl", "file-history", "todos", "tasks", "plans", "paste-cache"),
    ),
    "codex-cli": _State(
        variable="CODEX_HOME",
        folders=(".codex",),
        protected=(
            "config.toml",
            "AGENTS.md",
            "AGENTS.override.md",
            "hooks.json",
            "skills",
            "prompts",
            "rules",
            "plugins",
            "packages",
        ),
        private=("sessions", "archived_sessions", "history.jsonl"),
    ),
    # The private profile that Skynet makes for agy links to ``~/.gemini``.
    "antigravity": _State(folders=(".gemini",), protected=("settings.json", "GEMINI.md", "skills", "extensions")),
    "copilot": _State(
        variable="COPILOT_HOME",
        folders=(".copilot", "Library/Caches/copilot"),
        protected=("config.json", "mcp-config.json", "copilot-instructions.md", "agents", "skills", "hooks"),
        private=("session-state", "history-session-state"),
    ),
    "opencode": _State(
        folders=(
            ".config/opencode",
            ".local/share/opencode",
            ".local/state/opencode",
            ".cache/opencode",
            ".opencode",
        ),
        protected=("opencode.json", "opencode.jsonc", "AGENTS.md", "agent", "command", "plugin", "plugins", "skills"),
    ),
    "kiro": _State(
        folders=(".kiro", "Library/Application Support/kiro-cli", ".aws/sso/cache"),
        protected=("settings", "steering", "agents", "hooks", "skills"),
        private=("sessions",),
    ),
    "pi": _State(
        # The variable names ``~/.pi/agent``, so the names below also stand with that prefix.
        variable="PI_CODING_AGENT_DIR",
        folders=(".pi",),
        protected=(
            "agent/settings.json",
            "agent/AGENTS.md",
            "agent/extensions",
            "agent/skills",
            "agent/prompts",
            "settings.json",
            "AGENTS.md",
            "extensions",
            "skills",
            "prompts",
        ),
        private=("agent/sessions", "sessions"),
    ),
    "muse": _State(
        variable="MUSE_HOME",
        folders=(".muse", ".config/muse"),
        protected=("config.json", "settings.json", "AGENTS.md", "skills", "hooks"),
        private=("sessions",),
    ),
    "fx": _State(
        variable="FX_HOME",
        folders=(".fx",),
        protected=("config.json", "settings.json", "AGENTS.md", "skills", "hooks"),
        private=("sessions",),
    ),
}


class CliSandboxError(Exception):
    """The profile cannot close a CLI, so its turn must not start. The message is for the user."""


def _acp_state(provider_id: str) -> _State:
    """Return the usual state folders of an ACP agent that the user added.

    The registry does not say where an agent keeps its sign-in, so the names come from the agent's id.

    Args:
        provider_id: The provider, ``acp:<agent>``.

    Returns:
        The folders; an adapter of a built-in CLI gets that CLI's folders.
    """
    agent = provider_id.removeprefix(_ACP_PREFIX)
    for word, built_in in (("claude", "claude-code"), ("codex", "codex-cli"), ("gemini", "antigravity")):
        if word in agent:
            return _STATES[built_in]
    short = agent
    for suffix in ("-acp", "-cli", "-agent", "-code"):
        short = short.removesuffix(suffix)
    names = dict.fromkeys((agent, short, agent.split("-")[0]))
    return _State(
        folders=tuple(
            f"{parent}{name}"
            for name in names
            for parent in (".", ".config/", ".local/share/", ".local/state/", ".cache/", "Library/Application Support/")
        )
    )


def state_folder(provider_id: str, env: Mapping[str, str]) -> Path | None:
    """Return the CLI's main state folder.

    Args:
        provider_id: The chat provider.
        env: The CLI's environment.

    Returns:
        The folder, or ``None`` when no folder is known.
    """
    state = _STATES.get(provider_id) or _acp_state(provider_id)
    chosen = env.get(state.variable) if state.variable else None
    if chosen:
        return Path(chosen).expanduser()
    return Path.home() / state.folders[0] if state.folders else None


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


def _filters(kind: str, paths: Sequence[Path | str]) -> str:
    """Join one profile filter for each name of each path.

    Args:
        kind: ``literal``, ``subpath`` or ``prefix``.
        paths: The absolute paths.

    Returns:
        The filters, separated by spaces.
    """
    return " ".join(f'({kind} "{name}")' for path in paths for name in _names(path))


def _links(paths: Sequence[Path]) -> tuple[list[Path], list[Path]]:
    """Find the links among a CLI's setup files, since many users keep their setup in another folder.

    Args:
        paths: The setup files and folders.

    Returns:
        The links themselves, and what they and the links directly in these folders point to.
    """
    links = [path for path in paths if path.is_symlink()]
    inner: list[Path] = []
    for path in paths:
        try:
            inner += [entry for entry in path.iterdir() if entry.is_symlink()] if path.is_dir() else []
        except OSError:
            continue
    return links, [target for link in (*links, *inner) if (target := Path(os.path.realpath(link))).exists()]


def _link_filters(links: Sequence[Path]) -> str:
    """Join one profile filter for each link itself, not for what it points to.

    Args:
        links: The links.

    Returns:
        The filters, separated by spaces.
    """
    return " ".join(f'(literal "{name}/{link.name}")' for link in links for name in _names(link.parent))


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


def turn_profile(
    provider_id: str,
    binary: Path,
    *,
    workspace: Path,
    temp: Path,
    env: Mapping[str, str],
    port: int,
    transcript: str | None = None,
    closed: Sequence[Path] = (),
) -> str:
    """Write the ``sandbox-exec`` profile of one CLI turn. Later rules win.

    Args:
        provider_id: The chat provider.
        binary: The CLI's program.
        workspace: The run's private copy of the files.
        temp: The turn's private temporary folder.
        env: The CLI's environment, which can move its state folder.
        port: The port of the turn's empty MCP server, the only service on the Mac that the CLI may reach.
        transcript: The one folder under Claude Code's ``projects`` that belongs to this turn.
        closed: More folders that stay closed, such as the original repository.

    Returns:
        The profile. Its parameter ``PRIVATE`` is the folder with the provider's own files for this turn.
    """
    home = Path(os.path.realpath(Path.home()))
    state = _STATES.get(provider_id) or _acp_state(provider_id)
    main = state_folder(provider_id, env)
    folders = [*([main] if main else []), *(home / name for name in state.folders[1:])]
    files = [home / name for name in state.files]
    # With its folder moved, Claude Code keeps ``.claude.json`` inside it.
    moved = main is not None and bool(state.variable and env.get(state.variable))
    protected = [main / name for name in state.protected] if main else []
    private = [main / name for name in state.private] if main else []
    links, linked = _links(protected)
    own = _filters("subpath", [workspace, temp])
    program = _install_folder(Path(os.path.realpath(binary)))
    tools = [*(home / name for name in _TOOL_FOLDERS), *_home_program_folders(), program]
    named = [Path(value).expanduser() for value in cli_settings.value_for(provider_id, "extraFolders") or []]
    shared = _filters("subpath", [*_SHARED_ROOTS, home])
    keychain = home / "Library/Keychains"
    skynet: list[Path] = [Path(settings.logs_dir).absolute(), home / "Library/Application Support/Skynet", *closed]
    reopened: list[Path] = []
    if settings.local_state_dir:
        root = Path(settings.local_state_dir).absolute()
        skynet.append(root)
        if provider_id == "antigravity":
            reopened.append(root / "chat-providers" / "antigravity")
        if provider_id.startswith(_ACP_PREFIX):
            tools.append(root / "chat-providers" / "acp-tools")
        # An added account of the CLI lives in Skynet's own folder.
        if main is not None and main.absolute().is_relative_to(root / "cli-accounts"):
            reopened.append(main)
    secrets = app_env(SECRETS_FILE_ENV)
    always = [home / name for name in _ALWAYS_DENIED if name == ".ssh"]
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
        # The order matters: see the same rules in ``host_shell.scratch_profile``.
        "(allow network-outbound)",
        '(deny network-outbound (remote ip "localhost:*"))',
        f'(allow network-outbound (remote ip "localhost:{port}"))',
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        "(deny file-write*)",
        _rule("deny", _READ, shared),
        _rule("allow", _READ, _filters("literal", [home / name for name in _SHELL_STARTUP])),
        # The user's git name and ignore rules; they hold no key.
        _rule("allow", _READ, _filters("literal", [home / ".gitconfig"]), _filters("subpath", [home / ".config/git"])),
        _rule("allow", _READ, _filters("subpath", [*tools, *named, *linked, *(home / name for name in state.shared)])),
        _rule("allow", "file-write*", " ".join(_WRITABLE_DEVICES)),
        # Skynet closes here, so that a rule below can open only what this turn needs.
        _rule("deny", f"{_READ} file-write*", _filters("subpath", [*skynet, *([Path(secrets)] if secrets else [])])),
        _rule("allow", _READ, _filters("subpath", [path for path in tools if "acp-tools" in path.parts])),
        _rule("allow", f"{_READ} file-write*", _filters("subpath", [*folders, *reopened])),
        _rule("allow", f"{_READ} file-write*", "" if moved else _filters("prefix", files)),
        # The sign-in: a CLI that renews its token writes it back to the login keychain.
        _rule("allow", _READ, _filters("subpath", [keychain])),
        _rule("allow", _READ, _filters("literal", [home / "Library/Preferences/com.apple.security.plist"])),
        _rule("allow", "file-write*", _filters("prefix", [keychain / "login.keychain-db", keychain / ".fl"])),
        # Without this rule the agent could move the whole state folder away, change it, and move it back.
        _rule("deny", "file-write-unlink", _filters("literal", folders)),
        _rule("deny", "file-write*", _filters("subpath", protected), _link_filters(links)),
        _rule("deny", f"{_READ} file-write*", _filters("subpath", private)),
        _rule(
            "allow",
            f"{_READ} file-write*",
            _filters("subpath", [main / "projects" / transcript]) if main and transcript else "",
        ),
        _rule("deny", f"{_READ} file-write*", _filters("subpath", [*always, *closed])),
        _rule("allow", f"{_READ} file-write*", own),
        f'(allow {_READ} (subpath (param "PRIVATE")))',
        "(deny process-exec)",
        _rule(
            "allow",
            "process-exec",
            _filters("subpath", [*_EXEC_ROOTS, *tools, *folders, *reopened]),
            own,
        ),
        _rule("deny", "process-exec", _filters("literal", _NEVER_EXEC)),
        "(deny mach-lookup)",
        f"(allow mach-lookup {services})",
        "(deny appleevent-send)",
        "(deny lsopen)",
        "(deny network-outbound (remote unix-socket))",
        "(allow network-outbound "
        + " ".join(f'(remote unix-socket (path-literal "{path}"))' for path in _UNIX_SOCKETS)
        + ")",
        "(deny signal)",
        "(allow signal (target same-sandbox))",
    ]
    return "\n".join(filter(None, lines)) + "\n"


def write_launcher(
    folder: Path, command: Sequence[str], profile: str, *, turn_word: str = "", extra: Sequence[str] = ()
) -> Path:
    """Write the script that starts the real CLI inside the profile.

    Claude Code and Pi get files that the provider writes to its own ``skynet-*`` temporary folder after this
    script exists. The script finds that folder in the arguments and opens only it, because the folders of the
    user's chats beside it hold their MCP tokens.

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
        CliSandboxError: When this Mac has no ``sandbox-exec``.
    """
    if not SANDBOX_EXEC.is_file():
        raise CliSandboxError("This Mac has no sandbox-exec, so Skynet cannot protect the run from the CLI.")
    rules = folder / "profile.sb"
    rules.write_text(profile, encoding="utf-8")
    script = folder / "cli"
    start = f'exec {shlex.quote(str(SANDBOX_EXEC))} -D PRIVATE="$private" -f {shlex.quote(str(rules))} '
    start += shlex.join(command) + ' "$@"'
    temp = shlex.quote(tempfile.gettempdir())
    script.write_text(
        "\n".join(
            [
                "#!/bin/sh",
                f"echo $$ >> {shlex.quote(str(folder / PIDS_FILE))} || exit 126",
                "private=/dev/null",
                f"turn={'' if turn_word else '1'}",
                'for word in "$@"; do',
                '  case "$word" in',
                f"    {temp}/skynet-claude-*/mcp.json|{temp}/skynet-pi-*/*)",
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
