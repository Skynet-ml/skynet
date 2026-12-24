"""Wrap a command of the model on the user's Mac in the OS sandbox, as Claude Code's Bash sandbox does.

The sandbox is the published ``@anthropic-ai/sandbox-runtime`` package. The Mac app ships it and names
its launcher in ``APP_SANDBOX_RUNTIME``. The runtime takes one settings file for each start. macOS then
applies the rules to the command and to every process that it starts:

- Write only in the chat's folder and in one private temporary folder, but not in the files there that
  git, a shell, an editor or an agent runs or obeys later, outside the sandbox (``_protected``).
- Read all but the user's credential files and the app's own data (its database, secrets and CLI logins).
- Connect only to the hosts that the call names, through the runtime's own proxy. Localhost is closed.

The runtime starts nothing when its settings or its setup fail, so a command never runs without the
rules. The approval gate relies on that: a plain sandboxed command runs with no prompt
(``runs_in_sandbox`` in :mod:`.host_shell`), so these rules are then its only guard.

The rules do not cover the arguments and environment of the user's other processes: macOS lets a
sandboxed process read them (``KERN_PROCARGS2``), and the runtime has no setting for it. The backend
and the web app hold none of the app's secrets there (SKY-1182), but the backend can hold provider
keys from the user's shell. A running host CLI can hold its login (``CLAUDE_CODE_OAUTH_TOKEN``), and its
turn's token for the backend's tools, which is of no use in the sandbox because localhost is closed.
The runtime also leaves the keychain service open. The rules close the keychain files, so the items of the
login keychain cannot be read, but the names of other items stay visible. The setting's text says both.

A command can still make a subfolder look like a repository or a tool's project. That has an effect only
when the user later starts git or that tool in that subfolder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from ...config import SECRETS_FILE_ENV, app_env, settings
from .local_command_runner import SANDBOX_EXEC

SANDBOX_RUNTIME_ENV = "APP_SANDBOX_RUNTIME"

# Relative to the home folder: the logins that a command must not read. A command that needs one of
# them (ssh, aws, gcloud) runs outside the sandbox, when the user approves it.
_CREDENTIAL_PATHS = (
    ".ssh",
    ".aws",
    ".config/gcloud",
    ".azure",
    ".okta",
    ".vault-token",
    ".terraform.d/credentials.tfrc.json",
    ".terraformrc",
    ".gnupg",
    # The runtime leaves the keychain service open, and the app keeps its MCP sign-ins in the login keychain.
    "Library/Keychains",
    ".claude/.credentials.json",
    ".codex/auth.json",
    ".gemini/antigravity-cli/antigravity-oauth-token",
    ".gemini/antigravity-cli/antigravity-oauth-token-unified",
)
# The files of ~/.ssh that hold no secret: git over ssh and commit signing read them.
_PUBLIC_SSH_FILES = (".ssh/known_hosts", ".ssh/allowed_signers", ".ssh/*.pub")

# Files that a program outside the sandbox runs or obeys with no question. The runtime protects some of
# them, but only below the directory that the command starts in, and the model picks that directory.
_PROTECTED_NAMES = (
    ".bash_login",
    ".bash_logout",
    ".bash_profile",
    ".bashrc",
    ".profile",
    ".zlogin",
    ".zlogout",
    ".zprofile",
    ".zshenv",
    ".zshrc",
    ".envrc",
    ".gitconfig",
    ".gitmodules",
    ".ripgreprc",
    ".husky",
    ".idea",
    ".vscode",
    ".mcp.json",
    ".claude/agents",
    ".claude/commands",
    ".claude/hooks",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/skills",
    ".codex/config.toml",
    ".codex/hooks.json",
    ".cursor/hooks.json",
    ".cursor/mcp.json",
    ".gemini/settings.json",
)
# In a git folder: what names a program to run, and what points git at another folder with its own config.
_PROTECTED_GIT_NAMES = (
    "commondir",
    "config",
    "config.worktree",
    "hooks",
    "modules/**/config",
    "modules/**/hooks",
    "worktrees/*/commondir",
    "worktrees/*/config.worktree",
    "worktrees/*/gitdir",
)
_HOOKS_PATH = re.compile(r"\bhookspath\s*=\s*\"?([^\"\n#;]+)", re.IGNORECASE)
_SUBMODULE_PATH = re.compile(r"^\s*path\s*=\s*(.+?)\s*$", re.MULTILINE)

# The runtime finds "env" and "bash" on its own PATH before the sandbox starts. The user's PATH can name a
# folder that a command may write in.
_SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
# The runtime ends with code 0 when SIGTERM or SIGINT ends its child. This shell gives 128+n instead.
_KEEP_SIGNAL_CODE = ("/bin/sh", "-c", '"$@"; exit $?', "sh")

# A name with a dot, or *. before such a name. No IP address and no localhost: local services stay closed.
_HOST = re.compile(r"(\*\.(?=[^.]+\.))?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", re.IGNORECASE)
# The runtime reads its settings once, when it starts.
_SETTINGS_MAX_AGE_S = 24 * 60 * 60


def sandbox_problem() -> str | None:
    """Say why a command cannot run in the sandbox.

    Returns:
        The reason, or None when the sandbox can start.
    """
    launcher = app_env(SANDBOX_RUNTIME_ENV)
    if not launcher or not os.access(launcher, os.X_OK):
        return "the app has no sandbox runtime"
    if not SANDBOX_EXEC.exists():
        return "this machine has no macOS sandbox-exec"
    if not settings.local_state_dir:
        return "the app has no data folder"
    return None


def bad_host(hosts: Sequence[str]) -> str | None:
    """Return the first host that the sandbox does not take.

    Args:
        hosts: The hosts that a call names.

    Returns:
        The host, or None when all are host names.
    """
    return next((host for host in hosts if not _HOST.fullmatch(host)), None)


def sandboxed_argv(argv: Sequence[str], folder: Path, attachments: Path, allowed_domains: Sequence[str]) -> list[str]:
    """Build the command line that runs ``argv`` in the sandbox.

    Args:
        argv: The command line to run.
        folder: The chat's folder, the only folder of the user's that the command may write in.
        attachments: The chat's attached files, which stay readable inside the app's data folder.
        allowed_domains: The hosts that the command may connect to.

    Returns:
        The command line to start. It fails and runs nothing when the runtime rejects a host.

    Raises:
        OSError: When the settings file or the temporary folder cannot be made, or a git file cannot be read.
    """
    tmp = _private_tmp()
    launcher = app_env(SANDBOX_RUNTIME_ENV) or ""
    settings_file = _write_settings(_policy(folder, attachments, tmp, allowed_domains))
    if Path(argv[0]).name == "zsh":
        # zsh lowers the priority of a background job, which the sandbox refuses with a message for each one.
        argv = [argv[0], "-o", "NO_BG_NICE", *argv[1:]]
    return [
        "/usr/bin/env",
        f"PATH={_SYSTEM_PATH}",
        launcher,
        "--settings",
        str(settings_file),
        "--",
        # The runtime sets its own shared TMPDIR, so env sets these after it.
        "/usr/bin/env",
        f"PATH={os.environ.get('PATH', _SYSTEM_PATH)}",
        f"TMPDIR={tmp}",
        # zsh writes each heredoc at this prefix, which is /tmp/zsh by default.
        f"TMPPREFIX={tmp}/zsh",
        # npm and uv stop when they cannot write their cache in the home folder.
        f"npm_config_cache={tmp}/npm",
        f"UV_CACHE_DIR={tmp}/uv",
        *_KEEP_SIGNAL_CODE,
        *argv,
    ]


def _private_tmp() -> Path:
    """Return the temporary folder of sandboxed commands, and make it when it is missing.

    Returns:
        The folder, outside the app's data folder because the sandbox denies that one.

    Raises:
        OSError: When the path is a link or not a folder of this user's.
    """
    folder = Path(tempfile.gettempdir()).resolve() / f"skynet-sandbox-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    # A command may change this folder, so a link here could point the write rule at another folder.
    if folder.is_symlink() or folder.stat().st_uid != os.getuid():
        raise OSError(f"{folder} is not a private folder")
    return folder


def _policy(folder: Path, attachments: Path, tmp: Path, allowed_domains: Sequence[str]) -> dict[str, object]:
    """Build the runtime's settings for one command.

    Args:
        folder: The folder that the command may write in.
        attachments: The attached files that stay readable.
        tmp: The private temporary folder.
        allowed_domains: The hosts that the command may connect to.

    Returns:
        The settings, in the runtime's own format.
    """
    folder = folder.resolve()
    home = Path.home()
    private = [home / path for path in _CREDENTIAL_PATHS]
    private.append(Path(settings.local_state_dir))
    if secrets_file := app_env(SECRETS_FILE_ENV):
        # The Mac app keeps this file in its data folder, next to the database and the CLI logins.
        private.append(Path(secrets_file).parent)
    # A user can link a credential folder to another place, so the rules name the target too.
    shared_git = [common] if (common := _worktree_common_dir(folder)) else []
    denied = sorted({str(path) for entry in private for path in (entry.absolute(), entry.resolve())})
    return {
        # An open localhost would let a command use every service of the user, the backend included.
        "network": {"allowedDomains": list(allowed_domains), "deniedDomains": [], "allowLocalBinding": False},
        "filesystem": {
            "denyRead": denied,
            "allowRead": [*(str(home / path) for path in _PUBLIC_SSH_FILES), str(attachments)],
            "allowWrite": [{"path": str(path), "literal": True} for path in (folder, tmp, *shared_git)],
            # The chat's folder can be the home folder, so the denied files are closed for writes too.
            "denyWrite": sorted({*denied, *_protected(folder, shared_git)}),
        },
    }


def _read(path: Path) -> str:
    """Return the text of a git file, or nothing when there is no such file or no path can hold its text.

    Args:
        path: The file.
    """
    data = path.read_bytes() if path.is_file() else b""
    return "" if b"\0" in data else os.fsdecode(data)


def _worktree_common_dir(folder: Path) -> Path | None:
    """Return the git folder that a linked worktree shares with its main repository.

    Args:
        folder: The chat's folder, with no links in its path.

    Returns:
        The shared folder, or None when the chat's folder is not a linked worktree. The worktree's entry in
        the shared folder must name this folder too: a ``.git`` file alone could open any folder for writes.
    """
    git_file = folder / ".git"
    text = _read(git_file).strip()
    if git_file.is_symlink() or not text.startswith("gitdir:"):
        return None
    entry = (folder / text.removeprefix("gitdir:").strip()).resolve()
    common = (entry / (_read(entry / "commondir").strip() or ".")).resolve()
    back = _read(entry / "gitdir").strip()
    if entry.parent != common / "worktrees" or not back or (entry / back).resolve() != git_file:
        return None
    return common


def _protected(folder: Path, shared_git: Sequence[Path]) -> list[str]:
    """List what a command must not change in the folders that it may write in.

    The list starts from the chat's folder and its git folder, never from the command's own directory.

    Args:
        folder: The chat's folder, with no links in its path.
        shared_git: The git folder outside it that a linked worktree uses.

    Returns:
        Paths and glob patterns. The runtime applies each to all below it, and macOS compares them
        without case. A plain path also keeps its parent folders from being moved away or made.
    """
    git_file = folder / ".git"
    git = shared_git[0] if shared_git else git_file
    rules = [str(folder / name) for name in _PROTECTED_NAMES]
    rules += [f"{folder}/**/{name}" for name in _PROTECTED_NAMES]
    rules += [f"{folder}/**/.git/{name}" for name in _PROTECTED_GIT_NAMES]
    rules += [f"{git}/{name}" if "*" in name else str(git / name) for name in _PROTECTED_GIT_NAMES]
    # git takes a folder with HEAD, objects and refs for a repository, also with no .git in it.
    rules.append(str(folder / "HEAD"))
    if (folder / "HEAD").exists():
        rules += [str(folder / name) for name in ("commondir", "config", "hooks")]
    # The patterns do not stop a command that moves a whole git folder away and puts another in its place,
    # so the repositories, worktrees and submodules that are there now get plain paths.
    nested = {*folder.glob("*/.git"), *folder.glob("*/*/.git")}
    nested |= {folder / path / ".git" for path in _SUBMODULE_PATH.findall(_read(folder / ".gitmodules"))}
    for entry in git.glob("worktrees/*/gitdir"):
        rules += [str(entry), str(entry.with_name("commondir"))]
        nested.add((entry.parent / _read(entry).strip()).resolve())
    for place in {git_file, *nested}:
        target = place
        if place.is_symlink() or not place.is_dir():
            # This file or link names the git folder, and so does one that a command makes.
            rules.append(str(place))
            text = _read(place).strip()
            target = (place.parent / text.removeprefix("gitdir:").strip()).resolve()
            if not text.startswith("gitdir:"):
                continue
        rules += [str(target / name) for name in ("commondir", "config", "hooks")]
    home = Path.home().resolve()
    for config in (git / "config", git / "config.worktree", home / ".gitconfig", home / ".config/git/config"):
        for value in _HOOKS_PATH.findall(_read(config)):
            hooks = (folder / Path(value.strip()).expanduser()).resolve()
            # Another place is not writable, and a rule for /dev/null would break each command.
            if folder in hooks.parents:
                rules.append(str(hooks))
    if home == folder or folder in home.parents:
        # Too many hidden files here start a program at the next login or in the next terminal to list them.
        rules += [f"{home}/.*", str(home / "Library")]
    return rules


def _write_settings(policy: dict[str, object]) -> Path:
    """Write the settings where no sandboxed command can read or change them.

    Args:
        policy: The runtime's settings.

    Returns:
        The file. The same settings always give the same file. Files that no command used for a day go away.
    """
    text = json.dumps(policy, sort_keys=True)
    folder = Path(settings.local_state_dir) / "os-sandbox"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"{hashlib.sha256(text.encode()).hexdigest()}.json"
    oldest = time.time() - _SETTINGS_MAX_AGE_S
    for file in folder.iterdir():
        if file != target and file.stat().st_mtime < oldest:
            file.unlink(missing_ok=True)
    try:
        os.utime(target)
    except FileNotFoundError:
        # mkstemp gives mode 0600, and the rename shows no half-written file to a parallel command.
        handle, name = tempfile.mkstemp(dir=folder)
        with os.fdopen(handle, "w") as out:
            out.write(text)
        Path(name).replace(target)
    return target
