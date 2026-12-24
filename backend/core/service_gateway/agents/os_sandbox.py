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

The line of the protection: everything that Claude Code protects, plus what Skynet itself claims in its texts and
in this file. Claude Code's part is ``DANGEROUS_FILES``, the dangerous folders, ``.git/hooks`` and ``.git/config`` in
runtime 0.0.84. Skynet's part is the names in ``TOOL_PROJECT_FILES``, the git folder, and the places that a link or a
git config names. A place there that belongs to the user but that nobody can read stops each command: the rules
cannot name what is in it.

These cases stay open. The rules of the runtime, which Claude Code uses, leave each of them open too:

- A tool that is not in ``TOOL_PROJECT_FILES`` loads a file that a command wrote, such as ``.npmrc`` or ``.cargo``.
- A program that the user or a git config starts also starts other code of the project: ``npm run``, ``npx``,
  ``make``, a script that calls a script.
- A git config names a program in a way that shows no path: ``python3 -m pkg.mod``, ``ruby tools``, a folder name with
  a space, ``cd tools && ./x.sh``.
- A folder that only an alias of git names. The files that an alias names are closed.
- The system config of git, which is not read.
- A repository that a command writes into a subfolder with a plain name and no ``.git``. git in the chat's folder does
  not look at it. A program that its config names starts when the user, a shell prompt or a chat runs git inside that
  subfolder. Claude Code also cleans up after a command. Its docs do not say if that covers a subfolder.
- A clone of a folder that has a ``.git`` in one step (``clonefile``), also from outside the chat's folder. The copy
  keeps the config of the original, and a command cannot change it. But a program that this config names by a relative
  path is then looked up in the copy, where the command can write until it ends. The command can also add the copy to
  the index of the chat's repository. Then ``git status`` in the chat's folder starts that program. A rule for each
  file with that relative path at any depth would close normal folders: ``core.hooksPath = hooks`` would close
  ``src/hooks``.
- In a chat of the home folder, links and repositories more than two folders deep: a full search takes too long. The
  names themselves are closed at each depth.
"""

from __future__ import annotations

import contextlib
import errno
import fnmatch
import functools
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import stat
import string
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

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

# The project files that load a program or a setting with no new question, for each provider that the app
# starts (the ids of ``chat_providers.registry``) and for the other tools of a developer. A name closes the
# file or the whole folder, at any depth, also when it does not exist: the move of a prepared folder into
# place checks only the folder's own name. The page above an entry is where the names come from.
TOOL_PROJECT_FILES: dict[str, tuple[str, ...]] = {
    # code.claude.com/docs/en/claude-directory
    "claude-code": (".claude", ".mcp.json"),
    # learn.chatgpt.com/docs/config-file/config-reference
    "codex-cli": (".codex", ".agents"),
    # antigravity.google/docs/hooks, geminicli.com/docs/reference/configuration
    "antigravity": (".agents", ".agent", ".antigravity", ".gemini"),
    # docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference
    # Also .github, see _GITHUB_FILES.
    "copilot": (".copilot", ".claude", ".mcp.json"),
    # opencode.ai/docs/config, opencode.ai/docs/plugins
    "opencode": (".opencode", "opencode.json", "opencode.jsonc"),
    # kiro.dev/docs/custom-agents/configuration-reference, kiro.dev/docs/upgrade-guides/migrating-from-q
    "kiro": (".kiro", ".amazonq"),
    # docs.earendil.com/pi/latest/extensions
    "pi": (".pi", ".agents"),
    # dev.meta.ai/docs/muse-code/extending
    "muse": (".muse", ".agents", ".claude", ".codex"),
    # fx.sh/docs/configure-fx/configuration, fx.sh/docs/capabilities/skills
    "fx": (".fx", ".fx.json", ".mcp.json", ".claw"),
    # Programs that Bun packs, as some of these CLIs are, load these from the folder that they start in:
    # bun.com/docs/bundler/executables, bun.com/docs/runtime/environment-variables. Gemini loads .env too.
    "bun": (
        "bunfig.toml",
        ".env",
        ".env.local",
        ".env.development",
        ".env.development.local",
        ".env.production",
        ".env.production.local",
        ".env.test",
        ".env.test.local",
    ),
    # The agents of the ACP registry, which grows without a new version of the app: an agent that is not here
    # and that uses a folder of its own has no rule.
    "acp": (
        ".amp",
        ".augment",
        ".autohand",
        ".bob",
        ".cline",
        ".clinerules",
        ".codebuddy",
        ".cortex",
        ".crow",
        ".deepagents",
        ".devin",
        ".factory",
        ".gemini",
        ".gitlab",
        ".goose",
        ".grok",
        ".junie",
        ".kilo",
        ".kilocode",
        ".kimi",
        ".kimi-code",
        ".kimchi",
        ".poolside",
        ".qoder",
        ".qwen",
        ".stakpak",
        ".vibe",
        ".vtcode",
    ),
    # code.visualstudio.com/docs/agents/reference/mcp-configuration, cursor.com/docs/hooks, zed.dev/docs/tasks,
    # docs.devin.ai/desktop/cascade/hooks (Windsurf), docs.continue.dev/customize/deep-dives/mcp,
    # docs.roocode.com/features/mcp/using-mcp-in-roo, docs.trae.ai/ide/add-mcp-servers,
    # containers.dev/implementors/spec, docs.helix-editor.com/configuration,
    # jetbrains.com/help/idea/run-debug-configuration, neovim.io/doc/user/options ('exrc').
    # By convention, with no page: .continuerc.json, .run, .exrc, .nvimrc, .vimrc, .gvimrc.
    "editors": (
        ".continue",
        ".continuerc.json",
        ".cursor",
        ".devcontainer",
        ".devcontainer.json",
        ".exrc",
        ".gvimrc",
        ".helix",
        ".idea",
        ".nvim.lua",
        ".nvimrc",
        ".roo",
        ".run",
        ".trae",
        ".vimrc",
        ".vscode",
        ".windsurf",
        ".zed",
        "*.code-workspace",
    ),
    # The manuals of bash, zsh and ripgrep, and direnv.net/man/direnv.1.html.
    "shells": (
        ".bash_login",
        ".bash_logout",
        ".bash_profile",
        ".bashrc",
        ".envrc",
        ".profile",
        ".ripgreprc",
        ".zlogin",
        ".zlogout",
        ".zprofile",
        ".zshenv",
        ".zshrc",
    ),
    # mise.jdx.dev/configuration.html, mise.jdx.dev/tasks/task-discovery.html. These names also cover all that
    # mise loads from .config, which stays open for other tools. asdf-vm.com/manage/configuration.html:
    # a "path:" version in .tool-versions names a folder with programs.
    "mise": (
        ".mise",
        ".mise-tasks",
        ".mise.*.toml",
        ".mise.toml",
        ".miserc.*.toml",
        ".miserc.toml",
        ".tool-versions",
        "mise",
        "mise-tasks",
        "mise.*.toml",
        "mise.toml",
        "miserc.*.toml",
        "miserc.toml",
    ),
    "git": (".gitconfig", ".gitmodules", ".husky"),
}
_TOOL_NAMES = tuple(sorted({name for files in TOOL_PROJECT_FILES.values() for name in files}))
_TOOL_NAME = re.compile("|".join(fnmatch.translate(name.casefold()) for name in (*_TOOL_NAMES, ".github")))
# What Copilot loads from .github. In the top folder only these are closed, so that a command can still edit
# the workflows and templates there. In any other place all of .github is closed.
_GITHUB_FILES = ("agents", "copilot", "extensions", "hooks", "lsp.json", "mcp.json", "plugin", "skills")
# What add, commit, checkout, branch, merge, stash and gc write in a git folder, each by the start of its name
# up to the first other sign than a letter: ORIG_HEAD, next-index, FETCH_HEAD, MERGE_MSG, packed-refs and so on.
# All else there is closed: config, hooks, info, modules, worktrees, commondir, a rebase's list and more.
_GIT_WORK_NAMES = tuple(
    "auto cherry commit fetch gc head index lfs logs merge next objects orig packed refs reftable revert rr "  # noqa: SIM905
    "shallow sharedindex squash tag".split()
)
# A plain path of these also keeps the git folder itself, and the folders above it, in place.
_GIT_PINS = ("commondir", "config", "hooks")
# What starts a program or names one, in any git folder.
_GIT_FILES = (*_GIT_PINS, "config.worktree", "info")
# The runtime opens these for each command. The tool text and the setting's text promise two places only.
_RUNTIME_FOLDERS = ("/tmp/claude", "/private/tmp/claude", "~/.npm/_logs", "~/.claude/debug")
_HOME_VARIABLE = re.compile(r"\$HOME\b|\$\{HOME\}")
_SHELL_EXPANSION = re.compile(r"\$\{[^{}]*\}|\$\w+|\$\([^()]*\)|`[^`]*`")
_VALUE_PIECE = re.compile(r"[^\s\"'\\;|&()<>=`!${}:,]+")
# A path with more spaces than this is found only as a word of the shell or as the whole value.
_MAX_PATH_PIECES = 10
# git stops at this level of includes too.
_MAX_INCLUDE_LEVELS = 10
# The folder that Python, Node or Bun starts, also a plain word: python3 -B tools.
_FOLDER_PROGRAM = re.compile(r"\b(?:python[\d.]*|pypy[\d.]*|node|bun)[\"']?\s+(?:-\S+\s+)*[\"']?([^\s\"';|&]+)")
# No file has such a path. Any other error can hide one.
_MISSING = (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG)
# The signs that the search for paths in one git value may read, all its nested commands together.
_MAX_VALUE_WORK = 2_000_000
# macOS follows at most 32 links in one path. All links are closed, so a longer chain cannot become shorter.
_MAX_LINKS = 64
_MAX_FOLDERS = 300_000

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
        OSError: When the settings file or the temporary folder cannot be made, or a git file cannot be read,
            or the folder is too large to search.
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
    rules, files = _protected(folder, tmp, shared_git)
    return {
        # An open localhost would let a command use every service of the user, the backend included.
        "network": {"allowedDomains": list(allowed_domains), "deniedDomains": [], "allowLocalBinding": False},
        "filesystem": {
            "denyRead": denied,
            "allowRead": [*(str(home / path) for path in _PUBLIC_SSH_FILES), str(attachments)],
            "allowWrite": [{"path": str(path), "literal": True} for path in (folder, tmp, *shared_git)],
            # The chat's folder can be the home folder, so the denied files are closed for writes too.
            "denyWrite": [
                *sorted({*denied, *rules, *map(os.path.expanduser, _RUNTIME_FOLDERS)}),
                *({"path": path, "literal": True} for path in sorted(files)),
            ],
        },
    }


def _mode(path: str) -> int:
    """Return the type and the rights of what a path leads to, or 0 when nothing is there.

    Args:
        path: The path.

    Raises:
        OSError: When an error hides whether something is there.
    """
    try:
        return os.stat(path).st_mode  # noqa: PTH116
    except OSError as error:
        if error.errno in _MISSING:
            return 0
        raise


def _is_file(path: str, roots: Iterable[str]) -> bool:
    """Tell whether a path leads to a file.

    Args:
        path: The path.
        roots: The folders that a command may write in.

    Raises:
        OSError: When an error hides whether there is one, as in :func:`_follow`.
    """
    try:
        return stat.S_ISREG(_mode(path))
    except PermissionError:
        # This stops for a place that a command could open again. git cannot read any other one either.
        _follow(path, roots)
        return False


def _read(path: str, roots: Iterable[str]) -> str:
    """Return the text of a git file, or nothing when there is no such file or no path can hold its text.

    Args:
        path: The file.
        roots: The folders that a command may write in.
    """
    data = Path(path).read_bytes() if _is_file(path, roots) else b""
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
    roots = [str(folder)]
    text = _read(str(git_file), roots).strip()
    if git_file.is_symlink() or not text.startswith("gitdir:"):
        return None
    entry = (folder / text.removeprefix("gitdir:").strip()).resolve()
    common = (entry / (_read(str(entry / "commondir"), roots).strip() or ".")).resolve()
    back = _read(str(entry / "gitdir"), roots).strip()
    if entry.parent != common / "worktrees" or not back or (entry / back).resolve() != git_file:
        return None
    return common


def _closed_git_names(work_names: Sequence[str]) -> list[str]:
    """Build the patterns for each name in a git folder that starts as none of the work names.

    The runtime has no pattern for "all but", so each pattern takes the names that leave the work names at one
    letter. A name that starts with another sign than a letter, a digit or _ stays open: git has none.

    Args:
        work_names: The starts of the names that stay open, in lower case.

    Returns:
        The patterns, relative to the git folder.
    """
    starts = sorted({name[:end] for name in work_names for end in range(len(name))})
    rules = []
    for start in starts:
        next_letters = {name[len(start)] for name in work_names if name.startswith(start) and name != start}
        # The letters between two next letters are one range: macOS refuses a rule with a long set.
        gaps = re.split(f"[{''.join(next_letters)}]", string.ascii_lowercase)
        ranges = "".join(f"{gap[0]}-{gap[-1]}" for gap in gaps if gap)
        rules.append(f"{start}[0-9_{ranges}{ranges.upper()}]*")
    return rules


def _git_rules(git: Path, shared: bool) -> list[str]:
    """List what a command must not change in the git folder that it works with.

    Args:
        git: The git folder.
        shared: Whether linked worktrees use it, the chat's folder among them.

    Returns:
        Paths and patterns.
    """
    rules = [str(git / name) for name in _GIT_PINS]
    if not shared:
        return rules + [f"{git}/{name}" for name in _closed_git_names(_GIT_WORK_NAMES)]
    rules += [f"{git}/{name}" for name in _closed_git_names((*_GIT_WORK_NAMES, "worktrees"))]
    rules += [f"{git}/worktrees/*/{name}" for name in _closed_git_names(_GIT_WORK_NAMES)]
    rules += [f"{entry}/{name}" for entry in _worktree_entries(git) for name in ("commondir", "gitdir")]
    return rules


def _worktree_entries(git: Path) -> list[str]:
    """Return the folders that a git folder has for its linked worktrees.

    Args:
        git: The git folder.

    Raises:
        OSError: When they cannot be listed.
    """
    entries = _list(f"{git}/worktrees")
    return [f"{git}/worktrees/{name}" for name in entries.folders] if entries else []


def _key(path: str) -> str:
    """Return the form in which two spellings of one path are equal, as macOS compares names.

    Args:
        path: The path, with no links.
    """
    return unicodedata.normalize("NFD", path).casefold()


def _inside(path: str, roots: Iterable[str]) -> bool:
    """Tell whether a path is below one of the folders.

    Args:
        path: The path, with no links.
        roots: The folders, with no links.
    """
    return _key(path).startswith(tuple(f"{_key(root).rstrip('/')}/" for root in roots))


def _is_root(path: str, roots: Iterable[str]) -> bool:
    """Tell whether a path is one of the folders.

    Args:
        path: The path, with no links.
        roots: The folders, with no links.
    """
    return _key(path) in map(_key, roots)


def _check_hidden(path: str, error: OSError, roots: Iterable[str]) -> None:
    """Stop when a command could open a place again that cannot be read now.

    A rule for the place is not enough: what it leads to stays unknown, and a command that still runs has no
    such rule. A place of another user, or one that macOS itself closes, cannot be opened by a command.

    Args:
        path: The place.
        error: Why it cannot be read.
        roots: The folders that a command may write in.

    Raises:
        OSError: When the user owns the place and a command may write there.
    """
    if error.errno != errno.EACCES or not (_is_root(path, roots) or _inside(path, roots)):
        return
    try:
        owner = os.lstat(path).st_uid
    except PermissionError:
        # The folder above gives no right to look into it.
        path = os.path.dirname(path)  # noqa: PTH120
        owner = os.lstat(path).st_uid
    if owner == os.getuid():
        raise OSError(
            f"{path} cannot be read, so the sandbox cannot protect what is in it. "
            "Give yourself the right to read it (chmod u+rwx) and try again."
        ) from error


def _follow(path: str, roots: Iterable[str]) -> tuple[list[str], str]:
    """Follow a path as macOS does, one name at a time.

    Args:
        path: An absolute path. Parts of it can be links, and can be missing.
        roots: The folders that a command may write in.

    Returns:
        Each link on the way, at its own true place, and the place where the path ends, or where the user's
        rights end. A missing folder before a ``..`` counts as a link: a command could make a link there. For an
        existing one, a file in it that is closed anyway keeps the folder in place.

    Raises:
        OSError: When an error hides a link, and a command could change that.
    """
    links: list[str] = []
    here = ""
    parts = path.split("/")[::-1]
    while parts:
        part = parts.pop()
        if part in ("", "."):
            continue
        if part == "..":
            here = here.rpartition("/")[0]
            continue
        here = f"{here}/{part}"
        try:
            target = os.readlink(here)  # noqa: PTH115 - plain text keeps this fast for a large project.
        except OSError as error:
            if error.errno not in (*_MISSING, errno.EINVAL):
                _check_hidden(here, error, roots)
                return links, here
            if ".." in parts and not _is_root(here, roots):
                links.append(f"{here}/.git" if stat.S_ISDIR(_mode(here)) else here)
            continue
        links.append(here)
        if len(links) == _MAX_LINKS:
            break
        parts += target.split("/")[::-1]
        here = "" if target.startswith("/") else here.rpartition("/")[0]
    return links, here or "/"


class _Listing(NamedTuple):
    """The entries of one folder that the rules need."""

    folders: tuple[str, ...]
    links: tuple[str, ...]
    # The links and folders with a name from TOOL_PROJECT_FILES.
    tools: tuple[str, ...]
    git: bool
    bare: bool


@functools.lru_cache(maxsize=_MAX_FOLDERS)
def _list_version(folder: str, inode: int, mtime: int, ctime: int) -> _Listing:
    """Read a folder once for each version of it.

    Args:
        folder: The folder.
        inode: Its number on the disk.
        mtime: The time of the last change of its entries.
        ctime: The same, which no program can set back.
    """
    del inode, mtime, ctime
    folders, links, tools = [], [], []
    names = set()
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name.casefold()
            names.add(name)
            if entry.is_symlink():
                links.append(entry.name)
            elif name != ".git" and entry.is_dir(follow_symlinks=False):
                folders.append(entry.name)
            else:
                continue
            if _TOOL_NAME.match(name):
                tools.append(entry.name)
    bare = "head" in names and "objects" in names
    return _Listing(tuple(folders), tuple(links), tuple(tools), ".git" in names, bare)


def _list(folder: str) -> _Listing | None:
    """Return the entries of a folder.

    Args:
        folder: The path, with no links.

    Returns:
        The entries, or None when no folder is there.

    Raises:
        OSError: When the folder cannot be read.
    """
    try:
        info = os.lstat(folder)
        if stat.S_ISDIR(info.st_mode):
            return _list_version(folder, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
    except (FileNotFoundError, NotADirectoryError):
        pass
    return None


def _check_size(folders: int) -> None:
    """Stop a search that takes too long.

    Args:
        folders: The number of folders that the search read.

    Raises:
        OSError: Above the limit.
    """
    if folders > _MAX_FOLDERS:
        raise OSError(f"the folder has more than {_MAX_FOLDERS:,} folders, too many to protect in the sandbox")


def _every_path(names: Iterable[str], roots: Sequence[str], deep: bool = True) -> set[str]:
    """Return all places that decide what a protected name gives: the only way from a name to its rules.

    Args:
        names: Absolute paths of files and folders. They can be links, and can be missing.
        roots: The folders that a command may write in, with no links in their paths.
        deep: Whether to search the subfolders of a protected folder for links too.

    Returns:
        Each name, each link on its way, its final target, and the same for each link in a protected folder.
        Only places in ``roots``: a command can write in no other place, and a rule for /dev/null would break
        each command.

    Raises:
        OSError: When there are too many folders, or a command could open one that cannot be read now.
    """
    paths: set[str] = set()
    todo = [(name, True) for name in names]
    searched: set[str] = set()
    while todo:
        path, is_name = todo.pop()
        if is_name:
            links, path = _follow(path, roots)
            paths.update(links, [path])
        # A name that leads to a folder above the project (a link to "..") protects nothing of its own.
        if path in searched or _is_root(path, roots) or _inside(roots[0], [path]):
            continue
        searched.add(path)
        _check_size(len(searched))
        try:
            entries = _list(path)
        except OSError as error:
            _check_hidden(path, error, roots)
            paths.add(path)
            continue
        if entries:
            todo += [(f"{path}/{name}", True) for name in entries.links]
            if deep and _inside(path, roots):
                todo += [(f"{path}/{name}", False) for name in entries.folders]
    # macOS has no longer names or paths, and it refuses a rule that has one.
    return {
        path
        for path in paths
        if _inside(path, roots) and len(os.fsencode(path)) < 1024 and max(map(len, os.fsencode(path).split(b"/"))) < 256
    }


def _place(base: str, name: str) -> str:
    """Return the path that a git config names.

    Args:
        base: The folder of a relative name.
        name: The name, which can start with ~.
    """
    return os.path.join(base, os.path.expanduser(name.strip()))  # noqa: PTH111, PTH118 - Path.expanduser raises for an unknown user.


def _config_values(files: Collection[str], roots: Sequence[str]) -> dict[str, list[tuple[str, str]]]:
    """Return each key of some git configs with its value, as git reads them.

    One git reads all files. It gets the text on its input and no repository, so no setting in it can start
    a program. A line of our own before each file tells them apart.

    Args:
        files: The config files. A missing one has no values.
        roots: The folders that a command may write in.

    Returns:
        For each file, the keys as git writes them (``core.hookspath``) and the values.

    Raises:
        OSError: When a file cannot be read, or git does not read it.
    """
    texts = {file: Path(file).read_bytes() for file in files if _is_file(file, roots)}
    values: dict[str, list[tuple[str, str]]] = {file: [] for file in files}
    if not texts:
        return values
    mark = secrets.token_hex(16)
    order = list(texts)
    data = b"".join(
        f'\n\n[skynet "{mark}"]\n\tfile = {number}\n'.encode() + texts[file].removeprefix(b"\xef\xbb\xbf")
        for number, file in enumerate(order)
    )
    argv = ["/usr/bin/git", "config", "--file", "-", "--no-includes", "--null", "--list"]
    env = {"PATH": _SYSTEM_PATH, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    try:
        done = subprocess.run(argv, input=data, capture_output=True, check=True, cwd="/", env=env, timeout=10)
    except subprocess.CalledProcessError as error:
        if len(order) > 1:
            # Each file alone, so that the error names the bad one.
            return values | {file: _config_values([file], roots)[file] for file in order}
        reason = os.fsdecode(error.stderr).strip()
        raise OSError(f"git cannot read {order[0]}, so its programs cannot be protected ({reason})") from error
    except subprocess.TimeoutExpired as error:
        raise OSError("git did not read the git settings of the folder in 10 seconds. Try again.") from error
    file = order[0]
    for entry in filter(None, done.stdout.split(b"\0")):
        key, _, value = os.fsdecode(entry).partition("\n")
        if key == f"skynet.{mark}.file":
            file = order[int(value)]
        else:
            values[file].append((key, value))
    return values


@functools.lru_cache(maxsize=4096)
def _value_words(value: str) -> tuple[frozenset[str], frozenset[str]]:
    """Return the texts in a git value that can be paths.

    Args:
        value: The value. A leading ! is git's sign for a shell command.

    Returns:
        The words as sh reads them, the words of each word (``sh -c`` takes a command) and the whole value. A
        variable or a substitution before a path counts as the current folder. Then the other parts of the
        value: they find a file also when no shell can read the value.

    Raises:
        OSError: When the value is too complex.
    """
    words: set[str] = set()
    todo = [value.strip().removeprefix("!")]
    work = 0
    while todo:
        text = todo.pop()
        if text in words:
            continue
        work += len(text)
        if work > _MAX_VALUE_WORK:
            raise OSError(f"a git setting is too complex to protect the programs in it: {value[:60]}...")
        words.add(text)
        todo += [_SHELL_EXPANSION.sub(".", text), text.partition("=")[2]]
        lexer = shlex.shlex(text.replace("`", " "), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        # An open quote ends the words here. The other parts still have the files in such a value.
        with contextlib.suppress(ValueError):
            todo += list(lexer)
    pieces = [piece.span() for piece in _VALUE_PIECE.finditer(value)]
    parts = {
        value[start:end].replace("\\", "")
        for at, (start, _) in enumerate(pieces)
        for _, end in pieces[at : at + _MAX_PATH_PIECES]
    }
    return frozenset(words), frozenset(parts)


def _may_be(kind: Callable[[int], bool], path: str) -> bool:
    """Tell whether a path leads to something of one kind, or to something that cannot be read.

    Args:
        kind: The check of the mode.
        path: The path.
    """
    try:
        return kind(_mode(path))
    except OSError:
        return True


def _named_places(key: str, value: str, worktree: str) -> list[str]:
    """Return the places that a value of a git config can start or load.

    Args:
        key: The key.
        value: The value.
        worktree: The folder that git starts its programs in.

    Returns:
        Each existing file whose path is in the value. Also each word that looks like a path to a missing
        file, which a command could make, and each folder that is an argument (``python3 ./tools``). A place
        that cannot be read counts too: ``_every_path`` decides about it.
    """
    words, parts = _value_words(_HOME_VARIABLE.sub(lambda _: str(Path.home()), value))
    places = [place for text in words | parts if _may_be(stat.S_ISREG, place := _place(worktree, text))]
    if key.startswith(("branch.", "user.")):
        return places
    # One word that is a folder is data, such as safe.directory. The user starts an alias by its name.
    command = len(words) > 1 and not key.startswith("alias.")
    if command:
        folders = [_place(worktree, word) for word in _FOLDER_PROGRAM.findall(value)]
        places += [place for place in folders if _may_be(stat.S_ISDIR, place)]
    for word in words:
        # A word with a colon is a URL or a refspec.
        if ":" in word or not re.search(r"[/.]", word):
            continue
        place = _place(worktree, word)
        if not _may_be(bool, place) or (command and "/" in word and _may_be(stat.S_ISDIR, place)):
            places.append(place)
    return places


def _config_places(configs: Iterable[tuple[str, str]], roots: Sequence[str]) -> list[str]:
    """List what some git configs name: hooks, programs and other config files.

    Args:
        configs: Each config file, with the folder that git starts its programs in.
        roots: The folders that a command may write in.

    Returns:
        Absolute paths for :func:`_every_path`.

    Raises:
        OSError: When a config cannot be read, or one of the folders is itself a hooks folder.
    """
    places: list[str] = []
    seen: set[tuple[str, str]] = set()
    level = set(configs)
    depth = 0
    while level := level - seen:
        if depth > _MAX_INCLUDE_LEVELS:
            raise OSError(f"the git settings of the folder have more than {_MAX_INCLUDE_LEVELS} levels of includes")
        depth += 1
        seen |= level
        values = _config_values({config for config, _ in level}, roots)
        includes = set()
        for config, worktree in level:
            found = len(places)
            for key, value in values[config]:
                if key.startswith("include") and key.endswith(".path"):
                    # Also with a condition that is false now: a checkout can make it true. git takes the folder
                    # of the path as written, not of a link's target.
                    base, name = os.path.split(_place(os.path.dirname(config), value))  # noqa: PTH120
                    places.append(f"{base}/{name}")
                    includes.add((f"{_follow(base, roots)[1]}/{name}", worktree))
                elif key == "core.worktree":
                    # git starts the programs there, so read this config once more for that folder.
                    includes.add((config, _follow(_place(os.path.dirname(config), value), roots)[1]))  # noqa: PTH120
                elif key == "core.hookspath":
                    hooks = _place(worktree, value)
                    if value and _is_root(_follow(hooks, roots)[1], roots):
                        raise OSError(f"git runs hooks from this folder itself ({config}: core.hooksPath)")
                    places.append(hooks)
                else:
                    places += _named_places(key, value, worktree)
            if len(places) > found:
                # A repository that a command moves would find its programs in another place.
                places.append(config)
        level = includes
    return places


def _git_folders(place: str, roots: Sequence[str]) -> tuple[list[str], str, str]:
    """Find the git folder of a repository.

    Args:
        place: The ``.git`` of the repository: a folder, a link, or a file that names the folder.
        roots: The folders that a command may write in.

    Returns:
        The links on the way, the git folder, and the folder that has its config and hooks. They differ in a
        linked worktree.
    """
    links, git = _follow(place, roots)
    text = _read(git, roots).strip()
    if text.startswith("gitdir:"):
        more, git = _follow(os.path.join(os.path.dirname(place), text.removeprefix("gitdir:").strip()), roots)  # noqa: PTH118, PTH120
        links += more
    more, common = _follow(os.path.join(git, _read(f"{git}/commondir", roots).strip()), roots)  # noqa: PTH118
    return links + more, git, common


def _search(
    folder: str, home: str, levels: float, roots: Sequence[str]
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Search the chat's folder for what needs a rule of its own. Later searches read only changed folders.

    Args:
        folder: The chat's folder, with no links in its path.
        home: The home folder, with no links in its path.
        levels: How many levels of subfolders to read.
        roots: The folders that a command may write in.

    Returns:
        The links and folders with a tool's name, the ``.git`` places, the bare repositories, and the folders
        that cannot be read and that a command cannot open.

    Raises:
        OSError: When there are too many folders, or a command could open one that cannot be read now.
    """
    tools: list[str] = []
    gits: list[str] = []
    bare: list[str] = []
    unreadable: list[str] = []
    todo = [(folder, 0)]
    count = 0
    while todo:
        path, level = todo.pop()
        count += 1
        _check_size(count)
        try:
            entries = _list(path)
        except OSError as error:
            _check_hidden(path, error, roots)
            unreadable.append(path)
            continue
        if entries is None:
            continue
        tools += [f"{path}/{name}" for name in entries.tools]
        if entries.git:
            gits.append(f"{path}/.git")
        if entries.bare:
            bare.append(path)
        if level < levels:
            # A chat of the home folder may not write in these at all.
            closed = _is_root(path, [home])
            todo += [
                (f"{path}/{name}", level + 1)
                for name in entries.folders
                if not (closed and (name.startswith(".") or name == "Library"))
            ]
    return tools, gits, bare, unreadable


def _protected(folder: Path, tmp: Path, shared_git: Sequence[Path]) -> tuple[list[str], set[str]]:
    """List what a command must not change in the folders that it may write in.

    One rule holds at every depth: no command makes, moves or changes a ``.git``, or a file that a tool loads.
    It holds in each folder that a command may write in, because the move of a prepared folder checks only
    that folder's own name. Only the git folder of the chat's own repository has open parts. Where such a
    name is a link or a git config names a file, ``_every_path`` gives the other places to close.

    Args:
        folder: The chat's folder, with no links in its path.
        tmp: The private temporary folder.
        shared_git: The git folder outside the chat's folder that a linked worktree uses.

    Returns:
        Paths and glob patterns, and then the places from ``_every_path``, which are no patterns. The
        runtime applies each to all below it, and macOS compares them without case, also for signs that are
        not ASCII. A plain path also keeps its parent folders from being moved away or made.

    Raises:
        OSError: When the search or a git config fails, so that a rule could be missing.
    """
    top = str(folder)
    roots = [top, str(tmp), *map(str, shared_git)]
    home = str(Path.home().resolve())
    in_home = _is_root(home, [top]) or _inside(home, [top])
    rules = [f"{root}/**/{name}" for root in roots for name in _TOOL_NAMES]
    rules += [f"{root}/**/{name}" for root in roots[1:] for name in (".git", ".github")]
    rules += [f"{top}/*/**/{name}" for name in (".git", ".github")]
    github = [f"{top}/.github/{name}" for name in _GITHUB_FILES]
    rules += github
    for git in shared_git:
        rules += _git_rules(git, shared=True)
    tools, gits, bare, unreadable = _search(top, home, 2 if in_home else math.inf, roots)
    # The names that the rules above close, unless they are links or have links in them.
    known = [*github, *(tool for tool in tools if tool.casefold() != f"{top}/.github".casefold())]
    # The user's own startup files can be links into this folder.
    known += [f"{home}/{name}" for name in _TOOL_NAMES if "*" not in name]
    named: list[str] = []
    configs = [(f"{entry}/config.worktree", top) for git in shared_git for entry in _worktree_entries(git)]
    # git takes a folder with HEAD, objects and refs for a repository, also with no .git in it.
    rules.append(f"{top}/HEAD")
    worktrees = {top, *bare}
    for repository in bare:
        # git starts the programs of a bare repository in it.
        configs += [(f"{repository}/{name}", repository) for name in ("config", "config.worktree")]
        rules += [f"{repository}/{name}" for name in _GIT_FILES]
        known += [f"{repository}/{name}" for name in _GIT_FILES]
    if top in bare:
        rules += [f"{top}/modules", f"{top}/worktrees"]
    # A repository above the chat's folder can name programs in it.
    above = [f"{parent}/.git" for parent in folder.parents if os.path.lexists(parent / ".git")]
    for place in [f"{top}/.git", *above, *gits]:
        worktree = place.removesuffix("/.git") or "/"
        links, git, common = _git_folders(place, roots)
        named += links
        if place not in above and (os.path.islink(place) or not os.path.isdir(place)):  # noqa: PTH112, PTH114
            # This file or link names the git folder, and so does one that a command makes.
            rules.append(place)
        for part in {git, common}:
            known += [f"{part}/{name}" for name in _GIT_FILES]
            configs += [(f"{part}/{name}", worktree) for name in ("config", "config.worktree")]
            if _inside(part, [top]) and os.path.basename(part) != ".git":  # noqa: PTH119
                # A git folder with another name, which the rule for .git does not cover.
                rules += [f"{part}/{name}" for name in _GIT_FILES]
        if worktree == top and _inside(git, [top]) and os.path.isdir(git):  # noqa: PTH112
            rules += _git_rules(Path(git), shared=False)
        worktrees.add(worktree)
    for config in (f"{home}/.gitconfig", f"{home}/.config/git/config"):
        named.append(config)
        configs += [(config, worktree) for worktree in worktrees]
    named += _config_places(configs, roots)
    files = _every_path(known, roots, not in_home) - {name for name in known if not os.path.islink(name)}  # noqa: PTH114
    files |= _every_path([*named, *unreadable], roots, not in_home)
    if in_home:
        # Too many hidden files here start a program at the next login or in the next terminal to list them.
        rules += [f"{home}/.*", f"{home}/Library"]
    return rules, files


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
