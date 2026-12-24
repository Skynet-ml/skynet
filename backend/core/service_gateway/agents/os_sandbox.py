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

A list of names can never be complete: a tool that is not in ``TOOL_PROJECT_FILES`` can load a file that a
command wrote. A program that the user or a git config starts can also start other code of the project
(``npm run``, ``npx``, ``make``, a script that calls a script). No rule can follow that.

Two ways to make a repository stay open, because the runtime has no rule for them:

- A command can write the files of a repository into a subfolder with a plain name and no ``.git``. git in
  the chat's folder does not look at it. A program that its config names starts when the user, a shell prompt
  or a chat runs git inside that subfolder.
- macOS can clone a folder that has a ``.git`` in one step (``clonefile``). The copy keeps the config of the
  original, and a command cannot change it. But a program that this config names by a relative path is then
  looked up in the copy, where the command can write until it ends.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
import shlex
import string
import subprocess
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
# The runtime opens these for each command. The tool text and the setting's text promise two places only.
_RUNTIME_FOLDERS = ("/tmp/claude", "/private/tmp/claude", "~/.npm/_logs", "~/.claude/debug")
# A git config that git itself refuses: the names that matter there, and each value.
_RAW_CONFIG_LINE = re.compile(r"([\w-]+)[ \t]*=[ \t]*(.*)")
_RAW_CONFIG_KEYS = {"path": "include.path", "hookspath": "core.hookspath"}
_HOME_VARIABLE = re.compile(r"\$HOME\b|\$\{HOME\}")
_SHELL_EXPANSION = re.compile(r"\$\{[^{}]*\}|\$\w+|\$\([^()]*\)|`[^`]*`")
_VALUE_PIECE = re.compile(r"[^\s\"'\\;|&()<>=`!${}:,]+")
# A path with more spaces than this is found only as a word of the shell or as the whole value.
_MAX_PATH_PIECES = 10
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
    rules, config_files = _protected(folder, tmp, shared_git)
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
                *({"path": path, "literal": True} for path in sorted(config_files)),
            ],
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
    rules += [str(entry / name) for entry in git.glob("worktrees/*") for name in ("commondir", "gitdir")]
    return rules


def _place(base: Path, name: str) -> Path:
    """Return the path that a git config names.

    Args:
        base: The folder of a relative name.
        name: The name, which can start with ~.
    """
    return base / os.path.expanduser(name.strip())  # noqa: PTH111 - Path.expanduser raises for an unknown user.


@functools.lru_cache(maxsize=256)
def _config_values(data: bytes) -> list[tuple[str, str]]:
    """Return each key of a git config with its value, as git reads them.

    git gets the text on its input and no repository, so no setting in it can start a program.

    Args:
        data: The content of the config file.

    Returns:
        The keys as git writes them (``core.hookspath``) and the values. When git refuses the file, each
        ``name = value`` in the text.
    """
    argv = ["/usr/bin/git", "config", "--file", "-", "--no-includes", "--null", "--list"]
    env = {"PATH": _SYSTEM_PATH, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    try:
        done = subprocess.run(argv, input=data, capture_output=True, check=True, cwd="/", env=env, timeout=10)
    except (OSError, subprocess.SubprocessError):
        lines = _RAW_CONFIG_LINE.findall(os.fsdecode(data).replace("\\\n", "").replace("\0", " "))
        return [(_RAW_CONFIG_KEYS.get(name.lower(), name), value.strip('" \t\r')) for name, value in lines]
    entries = [os.fsdecode(entry).partition("\n") for entry in done.stdout.split(b"\0")]
    return [(key, value) for key, _, value in entries]


def _shell_words(value: str) -> set[str]:
    """Return the words of a command as sh reads them, and the words of each word: ``sh -c`` takes a command.

    Args:
        value: The command. A leading ! is git's sign for a shell command.

    Returns:
        The words and the whole value. A variable or a substitution before a path counts as the current folder.
    """
    words: set[str] = set()
    todo = [value.strip().removeprefix("!")]
    while todo:
        text = todo.pop()
        if text in words:
            continue
        words.add(text)
        todo += [_SHELL_EXPANSION.sub(".", text), text.partition("=")[2]]
        lexer = shlex.shlex(text.replace("`", " "), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        # An open quote ends the words here. _named_files still finds the files in such a value.
        with contextlib.suppress(ValueError):
            todo += list(lexer)
    return words


def _named_files(key: str, value: str, worktree: Path) -> list[Path]:
    """Return the files that a value of a git config can start or load.

    Args:
        key: The key.
        value: The value.
        worktree: The folder that git starts its programs in.

    Returns:
        Each existing file whose path is in the value, also when no shell can read the value. Also each word
        that looks like a path and that does not exist: a command could make that file.
    """
    value = _HOME_VARIABLE.sub(lambda _: str(Path.home()), value)
    words = _shell_words(value)
    pieces = [piece.span() for piece in _VALUE_PIECE.finditer(value)]
    parts = {
        value[start:end].replace("\\", "")
        for at, (start, _) in enumerate(pieces)
        for _, end in pieces[at : at + _MAX_PATH_PIECES]
    }
    files = [place for text in words | parts if os.path.isfile(place := _place(worktree, text))]  # noqa: PTH113 - is_file raises for a long name.
    if not key.startswith(("branch.", "user.")):
        # A word with a colon is a URL or a refspec.
        paths = [_place(worktree, word) for word in words if re.search(r"[/.]", word) and ":" not in word]
        files += [place for place in paths if not os.path.lexists(place)]
    return files


def _config_files(config: Path, worktree: Path, folder: Path, seen: set[Path]) -> list[str]:
    """List the files in the chat's folder that a git config names: hooks, programs and other config files.

    Args:
        config: The config file.
        worktree: The folder that git starts its programs in.
        folder: The chat's folder.
        seen: The config files that this function read before.

    Returns:
        Paths. Another place is not writable, and a rule for /dev/null would break each command.
    """
    if config in seen:
        return []
    seen.add(config)
    includes, named = [], []
    for key, value in _config_values(config.read_bytes() if config.is_file() else b""):
        if key.startswith("include") and key.endswith(".path"):
            # Also with a condition that is false now: a checkout can make it true.
            includes.append(_place(config.parent, value))
        elif key == "core.hookspath":
            named.append(_place(worktree, value))
        else:
            named += _named_files(key, value, worktree)
    # A program can be a link, so the rules name the link and its target.
    places = {str(place) for name in (*includes, *named) for place in (os.path.normpath(name), name.resolve())}
    inside = os.path.join(folder, "").casefold()  # noqa: PTH118 - Path drops the last slash.
    # macOS has no longer names or paths, and it refuses a rule that has one.
    rules = [
        place
        for place in places
        if place.casefold().startswith(inside)
        and len(os.fsencode(place)) < 1024
        and max(map(len, os.fsencode(place).split(b"/"))) < 256
    ]
    for include in includes:
        rules += _config_files(include.resolve(), worktree, folder, seen)
    return rules


def _protected(folder: Path, tmp: Path, shared_git: Sequence[Path]) -> tuple[list[str], list[str]]:
    """List what a command must not change in the folders that it may write in.

    One rule holds at every depth: no command makes, moves or changes a ``.git``, or a file that a tool loads.
    It holds in each folder that a command may write in, because the move of a prepared folder checks only
    that folder's own name. Only the git folder of the chat's own repository has open parts.

    Args:
        folder: The chat's folder, with no links in its path.
        tmp: The private temporary folder.
        shared_git: The git folder outside the chat's folder that a linked worktree uses.

    Returns:
        Paths and glob patterns, and then the files that a git config names, which are no patterns. The
        runtime applies each to all below it, and macOS compares them without case, also for signs that are
        not ASCII. A plain path also keeps its parent folders from being moved away or made.
    """
    names = sorted({name for files in TOOL_PROJECT_FILES.values() for name in files})
    rules = [f"{root}/**/{name}" for root in (folder, tmp, *shared_git) for name in names]
    rules += [f"{root}/**/{name}" for root in (tmp, *shared_git) for name in (".git", ".github")]
    rules += [f"{folder}/*/**/{name}" for name in (".git", ".github")]
    rules += [str(folder / ".github" / name) for name in _GITHUB_FILES]
    for git in shared_git:
        rules += _git_rules(git, shared=True)
    # git takes a folder with HEAD, objects and refs for a repository, also with no .git in it.
    bare = [entry.parent for entry in (*folder.glob("*/HEAD"), *folder.glob("*/*/HEAD"))]
    rules += [str(repository / name) for repository in bare for name in _GIT_PINS if (repository / "objects").is_dir()]
    rules.append(str(folder / "HEAD"))
    if (folder / "HEAD").exists():
        rules += [str(folder / name) for name in (*_GIT_PINS, "config.worktree", "info", "modules", "worktrees")]
    nested = {*folder.glob("*/.git"), *folder.glob("*/*/.git")}
    nested |= {folder / path / ".git" for path in _SUBMODULE_PATH.findall(_read(folder / ".gitmodules"))}
    configs = [(git / "config", folder) for git in shared_git]
    configs += [(config, folder) for git in shared_git for config in git.glob("worktrees/*/config.worktree")]
    for place in (folder / ".git", *sorted(nested)):
        git = place.resolve()
        if place.is_symlink() or not place.is_dir():
            # This file or link names the git folder, and so does one that a command makes.
            rules.append(str(place))
            text = _read(place).strip()
            if text.startswith("gitdir:"):
                git = (place.parent / text.removeprefix("gitdir:").strip()).resolve()
        if folder in git.parents and git.name != ".git":
            # A git folder with another name, which the rule for .git does not cover.
            rules += [str(git / name) for name in _GIT_PINS]
        if place.parent == folder and folder in git.parents and git.is_dir():
            rules += _git_rules(git, shared=False)
        configs += [(git / name, place.parent) for name in ("config", "config.worktree")]
    home = Path.home().resolve()
    configs += [(home / name, folder) for name in (".gitconfig", ".config/git/config")]
    seen: set[Path] = set()
    files = [file for config, worktree in configs for file in _config_files(config, worktree, folder, seen)]
    if home == folder or folder in home.parents:
        # Too many hidden files here start a program at the next login or in the next terminal to list them.
        rules += [f"{home}/.*", str(home / "Library")]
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
