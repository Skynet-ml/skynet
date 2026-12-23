"""Wrap a command of the model on the user's Mac in the OS sandbox, as Claude Code's Bash sandbox does.

The sandbox is the published ``@anthropic-ai/sandbox-runtime`` package. The Mac app ships it and names
its launcher in ``APP_SANDBOX_RUNTIME``. The runtime takes one settings file for each start. macOS then
applies the rules to the command and to every process that it starts:

- Write only in the chat's folder and in one private temporary folder.
- Read all but the user's credential files and the app's own data (its database, secrets and CLI logins).
- Connect only to the hosts that the call names, through the runtime's own proxy. Localhost is closed.

The runtime starts nothing when its settings or its setup fail, so a command never runs without the
rules. The approval gate relies on that: a plain sandboxed command runs with no prompt
(``runs_in_sandbox`` in :mod:`.host_shell`), so these rules are then its only guard.

The rules do not cover the arguments and environment of the user's other processes: macOS lets a
sandboxed process read them (``KERN_PROCARGS2``), and the runtime has no setting for it. The backend
and the web app hold none of the app's secrets there (SKY-1182), but the backend can hold provider
keys from the user's shell. A running host CLI can hold its login, and its turn's token for the
backend's tools, which is of no use in the sandbox because localhost is closed.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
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
        OSError: When the settings file or the temporary folder cannot be made.
    """
    tmp = _private_tmp()
    launcher = app_env(SANDBOX_RUNTIME_ENV) or ""
    settings_file = _write_settings(_policy(folder, attachments, tmp, allowed_domains))
    return [
        launcher,
        "--settings",
        str(settings_file),
        "--",
        # The runtime sets its own shared TMPDIR, so env sets these after it.
        "/usr/bin/env",
        f"TMPDIR={tmp}",
        # zsh writes each heredoc at this prefix, which is /tmp/zsh by default.
        f"TMPPREFIX={tmp}/zsh",
        # npm and uv stop when they cannot write their cache in the home folder.
        f"npm_config_cache={tmp}/npm",
        f"UV_CACHE_DIR={tmp}/uv",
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
    home = Path.home()
    private = [home / path for path in _CREDENTIAL_PATHS]
    private.append(Path(settings.local_state_dir))
    if secrets_file := app_env(SECRETS_FILE_ENV):
        # The Mac app keeps this file in its data folder, next to the database and the CLI logins.
        private.append(Path(secrets_file).parent)
    # A user can link a credential folder to another place, so the rules name the target too.
    denied = sorted({str(path) for entry in private for path in (entry.absolute(), entry.resolve())})
    return {
        # An open localhost would let a command use every service of the user, the backend included.
        "network": {"allowedDomains": list(allowed_domains), "deniedDomains": [], "allowLocalBinding": False},
        "filesystem": {
            "denyRead": denied,
            "allowRead": [*(str(home / path) for path in _PUBLIC_SSH_FILES), str(attachments)],
            "allowWrite": [{"path": str(folder), "literal": True}, {"path": str(tmp), "literal": True}],
            # The chat's folder can be the home folder, so the denied files are closed for writes too.
            "denyWrite": denied,
        },
    }


def _write_settings(policy: dict[str, object]) -> Path:
    """Write the settings where no sandboxed command can read or change them.

    Args:
        policy: The runtime's settings.

    Returns:
        The file. The same settings always give the same file, so a running command keeps its own.
    """
    text = json.dumps(policy, sort_keys=True)
    folder = Path(settings.local_state_dir) / "os-sandbox"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"{hashlib.sha256(text.encode()).hexdigest()}.json"
    if not target.exists():
        # mkstemp gives mode 0600, and the rename shows no half-written file to a parallel command.
        handle, name = tempfile.mkstemp(dir=folder)
        with os.fdopen(handle, "w") as file:
            file.write(text)
        Path(name).replace(target)
    return target
