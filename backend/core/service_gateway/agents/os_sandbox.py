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
git config names. A place there that belongs to the user but that the app cannot read stops each command: the rules
cannot name what is in it.

These cases stay open. The rules of the runtime, which Claude Code uses, leave each of them open too:

- A tool that is not in ``TOOL_PROJECT_FILES`` loads a file that a command wrote, such as ``.npmrc`` or ``.cargo``.
- A program that the user or a git config starts also starts other code of the project: ``npm run``, ``npx``,
  ``make``, a script that calls a script.
- A git config names a program in a way that shows no path: ``python3 -m pkg.mod``, ``node tools/x`` for
  ``tools/x.js``, a folder name with a space, a folder with a plain name after another program (``cd tools && ./x.sh``,
  ``make -C tools``), a pattern (``./too*/x``, ``t{ools,no}/x``), a name that is only a part of a word (``${D#x}/y``,
  ``${X/a/tools}/y``) or that another program makes or uses (``$(dirname tools/a)/x``, ``printf -vd tools; $d/x``,
  ``system`` in awk, ``find tools -name x -exec {} \\;``), a name with a part that the shell takes away
  (``python3 to'ol's``, ``nice py\\thon3 tools``, ``py${X}thon3 tools``), a file that curl writes and that a later
  command starts (``curl -o f``, ``curl -K -``), a file whose name starts with a space (``>" f"; sh " f"``), a file that
  one setting writes (``echo tools | awk '{print $1 "/x"}' >f``) and that another setting starts (``sh f``), code that
  ``less -k tools`` loads, a short or rare option that starts a program (``delta --pag x``, ``delta --config=tools``,
  ``age -j x``, ``security -i``), or the repository itself or a folder above it (``python3 .``).
  After Python, Node, Bun and the shells, each later word is closed. After another program (``ruby hook``), a word with
  no dot and no slash is closed only when it is a file.
- A folder, or a missing file with a plain name, that only an alias of git names (``!bun run build``), and a missing
  place with a plain name in the value of a key that is not in ``_GIT_KEYS``. When that key is of another tool, a folder
  with a plain name also stays open, unless the key ends in a word like ``path`` or ``hooks``: such a word is almost
  always the name of a branch or a setting. The other places that they name are closed.
- Git settings that the app cannot see: the environment of the user's own terminal, and the system config of a git that
  is not in ``_SYSTEM_CONFIGS``. The app reads the ``GIT_CONFIG_*`` and ``XDG_CONFIG_HOME`` of its own environment, but
  not ``GIT_CONFIG_PARAMETERS`` or the variables that name a program, such as ``GIT_SSH_COMMAND``.
- A repository that no git config names: the user types its path after ``git fetch``.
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
- A command that still runs changes a folder after the last read for the next command, or gives an entry new names so
  often that each of the ``_MAX_READS`` reads misses it. The rules of each command close the protected names themselves,
  also in a new folder.

Some limits are on normal work. git takes a folder with a file ``HEAD`` for a repository, and macOS compares names without
case. So a command cannot make, move or delete a folder ``head`` at the top of the chat's folder. It can change the
files in one that is there. A folder that a git config names as a repository, such as the source of a local clone,
cannot be moved or deleted, and one that is missing cannot be made. The same goes for a folder or a file that the value
of an unknown key names, and there a command cannot write at all: ``lfs.storage = ./data`` closes the folder ``data``,
and ``extensions.refStorage = reftable`` closes ``reftable``, because that value can also be a path. When a command in
a git config gives a text that the app cannot know (``$(...)``, a variable that the command sets) to a program, each
folder that a word of the command names is closed: ``for d in docs; do prog $d`` closes ``docs``. The same goes for a
program after a pipe: ``cat docs | prog`` closes ``docs``. Only the programs in ``_READERS`` and ``_READER_COMMANDS``
and the words that git itself adds are free of this, but not when they write a file and another command follows: a
credential helper that writes a log and then runs ``test "$1" = get`` closes ``test`` and ``get``. The ``>=`` of awk
counts as such a write. The value of a variable that a program can read is closed too
(``TOOLS=tools prog``). A remote whose URL git may not see closes a folder with its name too: that folder counts as the
repository.

On a disk that is not APFS (HFS+, exFAT, a server), each command reads each folder ``_MAX_READS`` times and keeps
nothing, because the times there do not prove that a folder is the same. That is slower in a very large folder.

A read of the disk that fails never counts as "nothing is there". ``_load``, ``_follow`` and ``_list`` stop the
command, or close the place when no command can open it. The questions of ``_may_be`` get the answer that closes more.
"""

from __future__ import annotations

import contextlib
import ctypes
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
from urllib.parse import unquote

from ...config import SECRETS_FILE_ENV, app_env, settings
from ...platform_compat import IS_WINDOWS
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
# The innermost ones: each pass of _value_words takes away one level.
_SHELL_EXPANSION = re.compile(r"\$\{[^{}]*\}|\$\w+|\$\([^()]*\)|`[^`]*`")
# An expansion that starts a path, such as $PWD/bin. Then the signs around the texts that sh can put into a list:
# ${PATH:+$PATH:}bin holds "$PATH:" and "bin".
_PATH_START = re.compile(r"(?:~\+|\$\{\w+(?:[%#][^{}]*)?\}|\$\w+|\$\([^()]*\)|`[^`]*`)(?=[\"']*/)")
_LIST_SIGN = re.compile(r"\$\{\w+(?::?[-+=?])?|\$\w+|\}")
_CUT = "\0"
_ASSIGNMENT = re.compile(r"(\w+)\+?=(.*)", re.DOTALL)
# sed's own language, not a path: sed 's/key=.*/key=x/'. Only whole s/a/b/ texts, with no command of the shell in them.
_SED_TEXT = re.compile(r"\s(['\"])s([/|#,])(?:(?:(?!\1|\2|\$\(|`)(?:\\.|[^\\]))*\2){2}[gIp\d]*\1(?=\s|$)", re.DOTALL)
_SED = re.compile(r"\bsed(?:\s+-\w+|" + _SED_TEXT.pattern + ")+", re.DOTALL)
# awk's language, where $1 is no word of sh. Not one that can start a program.
_AWK_TEXT = re.compile(r"\b[gmn]?awk\b((?:(?!\s-f|\bawk)[^'\"|;&])*)'(?:(?!\bsystem\b|\bgetline\b)[^'|])*'")
# The names of the variables that a command sets: D=tools, ${D:=tools}, and "for d in tools" or "read d", where the name
# is a word. PATH=x is not one of them: what a command puts into it is looked at there.
_SET_NAME = re.compile(
    r"\$\{(\w+):?=|\b(?!\w*PATH\b)(\w+)\+?=|(?<![\w${./-])(?<!export )([A-Za-z_]\w*)(?![\w./:-]|\+?=)"  # D=x or a bare word
)
_USED_NAME = re.compile(r"\$\{?[#!]?(\w+)")
_VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)(?::?[-+=?]([^{}$`]*)|[%#][^{}$`]*)?\})")
# These commands print a full path, and so does the last one, for the program that it names.
_FULL_PATH = re.compile(
    r"\s*(?:(?:pwd|git rev-parse --(?:show|git)-[\w-]+|brew --prefix(?: [\w@.+-]+)?"
    r"|(?:dirname|basename) [\"'./]+(?: \.\w+)?|cd [\"'./]+\s*(?:&&|;)\s*pwd)(?: -P)?|(?:command -v|which) ([\w.+-]+))\s*"
)
# Only one with no other expansion in it: that one comes first.
_INNER_COMMAND = re.compile(r"\$\(((?:[^()`$]|\$(?!\{))*)\)|`((?:[^`$]|\$(?![({]))*)`")
# The two usual ways to name the words that git gives to a command: f() { ... "$1"; }; f and sh -c '... "$1"' --
# With another word after them, $1 can be a word of the command.
_GIT_WORD = r"(?:\s+(?:[\"']?\$(?:[@*]|\w+)[\"']?|%\w))*\s*"
_FUNCTION = re.compile(r"\s*(\w+)\s*\(\)\s*\{(.*)\}\s*;?\s*\1" + _GIT_WORD, re.DOTALL)
_SHELL_TEXT = re.compile(
    r"\s*(?:/bin/)?(?:ba|da|k|z)?sh\s+-c\s+(?:'([^']*)'|\"([^\"\\]*)\")(?:\s+(--?|\w+))?" + _GIT_WORD, re.DOTALL
)
_GIVES_WORDS = re.compile(r"\(\s*\)|(?<![\w-])(?:function|set)(?![\w-])|\s-\w*c\s")
_NUMBERED_WORD = re.compile(r"\$(?:[@*\d]|\{[@*\d]\})")
# In single quotes, $1 belongs to another language.
_QUOTED = re.compile(r"('[^']*')|\"(?:\\.|[^\"\\])*\"|\\.|[^'\"\\]+|.", re.DOTALL)
# The signs for a text that the app cannot know, and for a word of the command that stands in place of a variable.
_UNKNOWN, _DEFAULT = "\0", "\1"
_BRACES = re.compile(r"\{[^{}\s$`]*,[^{}\s$`]*\}")
_SHELL_TOKEN = re.compile(
    r"(\|\||&&|\|&?|[;&\n()])|(\s+)|((?:\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"|[<>]&|&>|[^\s\\'\"|;&()])+)|(.)", re.DOTALL
)
# What can stand before the name of a program.
_SHELL_WORDS = frozenset("{ } ! if then elif else fi do done esac while until time local exec command env".split())  # noqa: SIM905
_GROUP_WORDS = frozenset(("{", "if", "while", "until", "for", "case", "select"))
# These only read or print: an unknown word of them starts nothing. The others only do with one of these commands.
_READERS = frozenset(
    ": [ [[ age aws basename case cat curl cut delta dirname echo exit false for grep head jq less printf read return "  # noqa: SIM905
    "security sort tail test tput tr true wc".split()
)
_READER_COMMANDS = {
    "git": {"config", "log", "merge-file", "rev-parse", "shortlog", "show"},
    "op": {"read"},
    "openssl": {"enc"},
    "pass": {"show"},
    "vault": {"kv", "read"},
}
# What makes a reader start a program, load code or write a file: an option, or a script of sed that is more than a
# plain change.
_READER_STARTS = {
    "delta": re.compile(r"--pager"),
    "less": re.compile(r"\+[^+]*[|!]"),
    "openssl": re.compile(r"-(?:engine|out|provider)"),
    "sed": re.compile(r"(?:^|\s)(?!-[nErlu]+(?:\s|$)|[\d,$]*[pqd](?:\s|$)|s([/|#,])[^\s;]*\1[gIp\d]*(?:\s|$))\S"),
    "sort": re.compile(r"--c?o|(?:^|\s)-\S*o"),
}
# A command puts text into a file, but not into /dev/null or another output, and a next command follows.
_WRITES_FILE = re.compile(
    r">(?!&\s*[\d-]+(?![^\s;|&)])|[>|&]?\s*[\"']?/dev/(?:null|stdout|stderr|tty)(?![^\s;|&)\"']))"
    r"[>|&]?(?:\\?\s)*[\"'\\]*[^\s\"'\\;|&<>)]"
)
_NEXT_COMMAND = re.compile(r"[;\n`]|\$\(|\|\||(?<![<>])&(?!>)")
# The group is no folder: the name of a variable that the shell replaces, and the command in a last "; test $? -eq 0"
# and in "$(if test -f x".
_NO_FOLDER = re.compile(r"\\.|\$\{?(\w+)|[;&|]\s*(test)\s+\$\?[^\"]{0,20}$|\$\(if\s+(test)\s+-\w\s", re.DOTALL)
# A program with no slash comes from PATH, never from a folder of this name. sh -c '...' starts it too.
_FIRST_WORD = re.compile(r"\s*(?:!\s*)?(?:\w*sh\s+-c\s+[\"'])?([\w-]+)(?=\s)")
# The variables that git sets for the command of a merge or diff tool.
_TOOL_KEY = re.compile(r"(?:merge|diff)tool\..*\bcmd")
_GIT_TOOL_VARIABLES = ("BASE", "LOCAL", "MERGED", "REMOTE")
# The shell keeps a $ in these, so another command can take it away: echo '$tools' | tr -d '$'.
_KEEPS_DOLLAR = re.compile(r"'|<<")
# These change what the name of a reader starts, or what less and delta start.
_NEW_READER = re.compile(
    rf"(?<![\w-])(?:{'|'.join(sorted(map(re.escape, _READERS)))}|git|op|openssl|pass|sed|vault)\s*\(\s*\)"
    r"|(?<![\w-])(?:alias|function)\s|\bLESS(?:OPEN|CLOSE|KEY\w*)=|\bLESS=(?:\"[^\"+]*|'[^'+]*|[^\s\"'+=]*)\+"
)
_SYSTEM_PROGRAM = re.compile(r"(?:/usr(?:/local)?|/opt/homebrew)?/s?bin/(?=[^/]+$)")
# These start a file or a folder with any name.
_STARTER = re.compile(r"(?:python|pypy|node|bun|deno|perl|ruby|xargs|parallel|(?:ba|da|k|z|fi)?sh)[\d.]*")
_NAMED_VALUE = re.compile(r"(?<![\w-])(\w+)\+?=")
# A variable that holds folders with programs or modules, also when its value is a plain word, and those that never do.
_FOLDER_VARIABLE = re.compile(r"(?:PATH|LIB|HOME|DIR)$")
_PLAIN_VARIABLE = re.compile(r"AWS_(?:PROFILE|(?:DEFAULT_)?REGION)|COLUMNS|LANG|LC_[A-Z]+|LESS(?:CHARSET)?|TERM")
_VALUE_PIECE = re.compile(r"[^\s\"'\\;|&()<>=`!${}:,]+")
# A path with more spaces than this is found only as a word of the shell or as the whole value.
_MAX_PATH_PIECES = 10
# git stops at this level of includes too.
_MAX_INCLUDE_LEVELS = 10
# With more commands inside commands than this, each word of a value counts as a folder.
_MAX_COMMAND_LEVELS = 10
# What follows a program that starts a file or a folder with any name: python3 -W ignore tools, sh hook. The text after
# sh -c is a command and no file: its words would close normal folders.
_INTERPRETER = re.compile(
    r"(?:\b(?:python[\d.]*|pypy[\d.]*|node|bun)|(?<![\w.])(?:ba|da|k|z)?sh(?![\"'`)}]*\s+-\w*c\s))[\"'`)}]*\s+(.*)",
    re.DOTALL,
)
# What the value of each git key holds, from git-config(1) and the man page of each command. A key has its section and
# its last name here, in lower case, as git prints them. The name between them (remote.<name>.url) can be anything.
# A key that is not here can hold a path of any kind, so it closes the most.
_GIT_KEYS = {
    key: kind
    for kind, keys in {
        # A program, a command line for the shell, or a folder with modules that a program loads.
        "program": """
            browser.cmd browser.path core.alternaterefscommand core.askpass core.editor core.fsmonitor core.gitproxy
            core.pager core.sshcommand credential.helper diff.command diff.external diff.guitool diff.textconv diff.tool
            difftool.cmd difftool.path filter.clean filter.process filter.smudge gc.recentobjectshook
            gpg.defaultkeycommand gpg.program guitool.cmd help.browser hook.command imap.tunnel instaweb.browser
            instaweb.httpd instaweb.modulepath interactive.difffilter man.cmd man.path man.viewer merge.driver
            merge.guitool merge.tool mergetool.cmd mergetool.path pager.* remote.receivepack remote.uploadpack
            remote.vcs sendemail.cccmd sendemail.headercmd sendemail.sendmailcmd sendemail.smtpserver sendemail.tocmd
            sequence.editor submodule.update svn.authorsprog tar.command trailer.cmd trailer.command
            uploadpack.packobjectshook web.browser
        """,
        # A program that the user starts by the name of the alias.
        "alias": "alias.*",
        # A folder with hooks. git init and git clone copy those of a template into each new repository.
        "hooks": "core.hookspath init.templatedir",
        "include": "include.path includeif.path",
        # A repository, whose own config and hooks git uses: by its path, or by a URL or the name of a remote.
        "repository": "maintenance.repo scalar.repo submodule.gitdir",
        "url": """
            branch.pushremote branch.remote extensions.partialclone remote.pushdefault remote.pushurl remote.url
            remotes.* submodule.url
        """,
        # The name in the middle of the key takes the place of the value at the start of a URL.
        "rewrite": "url.insteadof url.pushinsteadof",
        # Other tools keep the name or the start of a branch here, or a repository of a host. It can look like a path.
        "branch": """
            branch.gh-merge-base branch.vscode-merge-base git-town-branch.parent git-town.main-branch gitflow.base
            gitflow.bugfix gitflow.develop gitflow.feature gitflow.hotfix gitflow.master gitflow.parent gitflow.prefix
            gitflow.release gitflow.support gitflow.versiontag remote.gh-resolved remote.glab-resolved
        """,
        # A path that is no plain data, for one key of a section whose other keys are data.
        "": "fsck.skiplist",
        # The documentation says that these hold a ref, a pattern, a name, a text, a number, one word of a list, or a
        # file or folder that git reads or writes as data. git only compares safe.directory, and git gui only lists
        # gui.recentrepo. Not here: a key whose value can name a program, a repository or any other path, such as
        # extensions.refstorage or pull.twohead.
        "data": """
            add.ignoreerrors advice.* am.keepcr am.messageid am.threeway apply.ignorewhitespace apply.whitespace
            attr.tree author.* bitmappseudomerge.decay bitmappseudomerge.maxmerges bitmappseudomerge.pattern
            bitmappseudomerge.samplerate bitmappseudomerge.stablesize bitmappseudomerge.stablethreshold
            bitmappseudomerge.threshold blame.blankboundary blame.coloring blame.date blame.ignorerevsfile
            blame.markignoredlines blame.markunblamablelines blame.showemail blame.showroot branch.autosetupmerge
            branch.autosetuprebase branch.description branch.merge branch.rebase branch.sort
            bundle.heuristic bundle.mode bundle.version
            checkout.defaultremote checkout.guess checkout.thresholdforparallelism checkout.workers clean.requireforce
            clone.defaultremotename clone.filtersubmodules clone.rejectshallow color.* column.* commit.cleanup
            commit.gpgsign commit.status commit.template commit.verbose commitgraph.changedpaths
            commitgraph.changedpathsversion commitgraph.generationversion commitgraph.maxnewfilters
            commitgraph.readchangedpaths committer.* completion.commands core.abbrev core.alternaterefsprefixes
            core.autocrlf core.bare core.bigfilethreshold core.checkroundtripencoding core.checkstat core.commentchar
            core.commentstring core.commitgraph core.compression core.createobject core.deltabasecachelimit core.eol
            core.excludesfile core.filemode core.filesreflocktimeout core.fsmonitorhookversion core.fsync
            core.fsyncmethod core.fsyncobjectfiles core.hidedotfiles core.ignorecase core.ignorestat core.lockfilepid
            core.logallrefupdates core.loosecompression core.maxtreedepth core.multipackindex core.notesref
            core.packedgitlimit core.packedgitwindowsize core.packedrefstimeout core.precomposeunicode
            core.prefersymlinkrefs core.preloadindex core.protecthfs core.protectntfs core.quotepath
            core.repositoryformatversion core.safecrlf core.sharedrepository core.sparsecheckout core.sparsecheckoutcone
            core.splitindex core.symlinks core.trustctime core.unsetenvvars core.untrackedcache core.usereplacerefs
            core.warnambiguousrefs core.whitespace credential.interactive credential.protectprotocol
            credential.sanitizeprompt credential.usehttppath credential.username credentialcache.ignoresighup
            credentialstore.locktimeoutms diff.algorithm diff.autorefreshindex diff.binary diff.cachetextconv
            diff.colormoved diff.colormovedws diff.context diff.dirstat diff.dstprefix diff.ignoresubmodules
            diff.indentheuristic diff.interhunkcontext diff.mnemonicprefix diff.noprefix diff.relative diff.renamelimit
            diff.renames diff.srcprefix diff.statgraphwidth diff.statnamewidth diff.submodule diff.suppressblankempty
            diff.trustexitcode diff.wordregex diff.wserrorhighlight diff.xfuncname difftool.guidefault difftool.prompt
            difftool.trustexitcode extensions.compatobjectformat extensions.noop extensions.noop-v1
            extensions.objectformat extensions.preciousobjects extensions.relativeworktrees
            extensions.submodulepathconfig extensions.worktreeconfig fastimport.unpacklimit feature.experimental
            feature.manyfiles fetch.all fetch.bundlecreationtoken fetch.fsckobjects fetch.negotiationalgorithm
            fetch.output fetch.parallel fetch.prune fetch.prunetags fetch.recursesubmodules fetch.showforcedupdates
            fetch.unpacklimit fetch.writecommitgraph format.attach format.cc format.commitlistformat
            format.coverfromdescription format.coverletter format.encodeemailheaders format.filenamemaxlength
            format.forceinbodyfrom format.from format.headers format.mboxrd format.noprefix format.notes format.numbered
            format.outputdirectory format.pretty format.signature format.signoff format.subjectprefix format.suffix
            format.thread format.to format.useautobase fsck.* fsmonitor.allowremote gc.aggressivedepth
            gc.aggressivewindow gc.auto gc.autodetach gc.autopacklimit gc.bigpackthreshold gc.cruftpacks gc.logexpiry
            gc.maxcruftsize gc.packrefs gc.pruneexpire gc.reflogexpire gc.reflogexpireunreachable gc.repackfilter
            gc.rerereresolved gc.rerereunresolved gc.worktreepruneexpire gc.writecommitgraph gitcvs.allbinary
            gitcvs.commitmsgannotation gitcvs.dbpass gitcvs.dbtablenameprefix gitcvs.dbuser gitcvs.enabled
            gitcvs.usecrlfattr gitweb.avatar gitweb.blame gitweb.category
            gitweb.description gitweb.grep gitweb.highlight gitweb.owner gitweb.patches gitweb.pickaxe
            gitweb.showsizes gitweb.snapshot gpg.format gpg.mintrustlevel grep.column
            grep.extendedregexp grep.fallbacktonoindex grep.fullname grep.linenumber grep.patterntype grep.threads
            gui.blamehistoryctx gui.commitmsgwidth gui.copyblamethreshold gui.diffcontext gui.displayuntracked
            gui.encoding gui.fastcopyblame gui.gcwarning gui.matchtrackingbranch gui.newbranchtemplate
            gui.pruneduringfetch gui.recentrepo gui.trustmtime guitool.argprompt guitool.confirm guitool.needsfile
            guitool.noconsole guitool.norescan guitool.prompt guitool.revprompt guitool.revunmerged guitool.title
            help.autocorrect help.format hook.enabled hook.event http.curloptresolve http.delegation http.emptyauth
            http.extraheader http.followredirects http.keepalivecount http.keepaliveidle http.keepaliveinterval
            http.lowspeedlimit http.lowspeedtime http.maxrequests http.maxretries http.maxretrytime http.minsessions
            http.noepsv http.postbuffer http.proactiveauth http.proxy http.proxyauthmethod
            http.proxysslcertpasswordprotected http.retryafter http.savecookies http.schannelcheckrevoke
            http.schannelusesslcainfo http.sslbackend http.sslcertpasswordprotected http.sslcerttype http.sslcipherlist
            http.sslkeytype http.ssltry http.sslverify http.sslversion http.useragent http.version i18n.*
            imap.authmethod imap.folder imap.host imap.pass imap.port imap.preformattedhtml imap.sslverify imap.user
            index.recordendofindexentries index.recordoffsettable index.skiphash index.sparse index.threads
            index.version init.defaultbranch init.defaultobjectformat init.defaultrefformat
            init.defaultsubmodulepathconfig instaweb.local instaweb.port interactive.singlekey log.abbrevcommit log.date
            log.decorate log.diffmerges log.excludedecoration log.follow log.graphcolors log.initialdecorationset
            log.mailmap log.showroot log.showsignature lsrefs.unborn mailinfo.scissors mailmap.blob mailmap.file
            maintenance.auto maintenance.autodetach maintenance.batchsize maintenance.enabled maintenance.schedule
            maintenance.splitfactor maintenance.strategy merge.autostash merge.branchdesc merge.conflictstyle
            merge.defaulttoupstream merge.directoryrenames merge.ff merge.log merge.name merge.recursive
            merge.renamelimit merge.renames merge.renormalize merge.stat merge.suppressdest merge.verbosity
            merge.verifysignatures mergetool.guidefault mergetool.hasoutput mergetool.hideresolved mergetool.keepbackup
            mergetool.keeptemporaries mergetool.prompt mergetool.trustexitcode mergetool.useautomerge
            mergetool.writetotemp notes.* pack.allowpackreuse pack.compression pack.deltacachelimit pack.deltacachesize
            pack.depth pack.indexversion pack.island pack.islandcore pack.packsizelimit pack.preferbitmaptips
            pack.readreverseindex pack.threads pack.usebitmapboundarytraversal pack.usebitmaps pack.usepathwalk
            pack.usesparse pack.window pack.windowmemory pack.writebitmaphashcache pack.writebitmaplookuptable
            pack.writereverseindex pretty.* promisor.acceptfromserver promisor.advertise promisor.checkfields
            promisor.quiet promisor.sendfields promisor.storefields protocol.allow protocol.version pull.autostash
            pull.ff pull.rebase push.autosetupremote push.default push.followtags push.gpgsign push.negotiate
            push.pushoption push.recursesubmodules push.usebitmaps push.useforceifincludes rebase.abbreviatecommands
            rebase.autosquash rebase.autostash rebase.backend rebase.forkpoint rebase.instructionformat
            rebase.maxlabellength rebase.missingcommitscheck rebase.rebasemerges rebase.reschedulefailedexec rebase.stat
            rebase.updaterefs receive.advertiseatomic receive.advertisepushoptions receive.autogc receive.certnonceseed
            receive.certnonceslop receive.denycurrentbranch receive.denydeletecurrent receive.denydeletes
            receive.denynonfastforwards receive.fsckobjects receive.hiderefs receive.keepalive receive.maxinputsize
            receive.procreceiverefs receive.shallowupdate receive.unpacklimit receive.updateserverinfo
            reftable.blocksize reftable.geometricfactor reftable.indexobjects reftable.locktimeout
            reftable.restartinterval remote.fetch remote.followremotehead remote.mirror
            remote.partialclonefilter remote.promisor remote.proxy remote.proxyauthmethod remote.prune remote.prunetags
            remote.push remote.serveroption remote.skipdefaultupdate remote.skipfetchall remote.tagopt repack.cruftdepth
            repack.cruftthreads repack.cruftwindow repack.cruftwindowmemory repack.midxmustcontaincruft
            repack.packkeptobjects repack.updateserverinfo repack.usedeltabaseoffset repack.usedeltaislands
            repack.writebitmaps replay.refaction rerere.autoupdate rerere.enabled revert.reference safe.barerepository
            safe.directory sendemail.aliasfiletype sendemail.annotate sendemail.bcc sendemail.blob sendemail.cc
            sendemail.chainreplyto sendemail.confirm sendemail.envelopesender sendemail.forbidsendmailvariables
            sendemail.from sendemail.identity sendemail.imapsentfolder sendemail.mailmap sendemail.multiedit
            sendemail.outlookidfix sendemail.signedoffbycc sendemail.smtpbatchsize sendemail.smtpdomain
            sendemail.smtpencryption sendemail.smtppass sendemail.smtprelogindelay sendemail.smtpserverport
            sendemail.smtpuser sendemail.suppresscc sendemail.suppressfrom sendemail.thread sendemail.to
            sendemail.transferencoding sendemail.useimaponly sendemail.validate sendemail.xmailer showbranch.default
            sparse.expectfilesoutsideofpatterns splitindex.maxpercentchange splitindex.sharedindexexpire ssh.variant
            stash.index stash.showincludeuntracked stash.showpatch stash.showstat status.aheadbehind status.branch
            status.comparebranches status.displaycommentprefix status.relativepaths status.renamelimit status.renames
            status.short status.showstash status.showuntrackedfiles status.submodulesummary submodule.active
            submodule.alternateerrorstrategy submodule.alternatelocation submodule.branch submodule.fetchjobs
            submodule.fetchrecursesubmodules submodule.ignore submodule.propagatebranches submodule.recurse
            tag.forcesignannotated tag.gpgsign tag.sort tar.umask trace2.configparams trace2.destinationdebug
            trace2.envvars trace2.eventbrief trace2.eventnesting trace2.maxfiles trace2.normalbrief trace2.perfbrief
            trailer.ifexists trailer.ifmissing trailer.key trailer.separators trailer.where transfer.advertiseobjectinfo
            transfer.advertisesid transfer.bundleuri transfer.credentialsinurl transfer.fsckobjects transfer.hiderefs
            transfer.unpacklimit uploadarchive.allowunreachable uploadpack.allowanysha1inwant uploadpack.allowfilter
            uploadpack.allowreachablesha1inwant uploadpack.allowrefinwant uploadpack.allowtipsha1inwant
            uploadpack.hiderefs uploadpack.keepalive uploadpackfilter.allow uploadpackfilter.maxdepth user.email
            user.name user.useconfigonly versionsort.suffix worktree.guessremote worktree.userelativepaths
        """,
    }.items()
    for key in keys.split()
}
_GIT_SECTIONS = {key.partition(".")[0] for key, kind in _GIT_KEYS.items() if kind != "branch"}
# The last name of a key of another tool that holds a folder, such as gitflow.path.hooks.
_FOLDER_KEY = re.compile(r"(?:hooks?|paths?|dirs?|bin)$")
# git runs the program git-remote-<helper> for such a URL, and git-remote-ext runs the text after it as a command.
_URL_HELPER = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9+.-]*::)+")
# git reads these in each repository. Homebrew's git has its own.
_SYSTEM_CONFIGS = ("/etc/gitconfig", "/opt/homebrew/etc/gitconfig", "/usr/local/etc/gitconfig")
# Stands for the settings that git takes from GIT_CONFIG_KEY_<n> and GIT_CONFIG_VALUE_<n>. No such file is there.
_ENV_CONFIG = "/GIT_CONFIG_COUNT"
# No file has such a path. Any other error can hide one.
_MISSING = (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG)
# How often one command reads a folder that changes all the time.
_MAX_READS = 5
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
    if IS_WINDOWS:
        return "a Windows PC has no command sandbox yet"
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
    folder = Path(tempfile.gettempdir()).resolve(strict=True) / f"skynet-sandbox-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    # A command may change this folder, so a link here could point the write rule at another folder.
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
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
    folder = folder.resolve(strict=True)
    home = Path.home()
    private = [home / path for path in _CREDENTIAL_PATHS]
    private.append(Path(settings.local_state_dir))
    if secrets_file := app_env(SECRETS_FILE_ENV):
        # The Mac app keeps this file in its data folder, next to the database and the CLI logins.
        private.append(Path(secrets_file).parent)
    # A user can link a credential folder to another place, so the rules name the target too.
    shared_git = [common] if (common := _worktree_common_dir(folder)) else []
    roots = [str(path) for path in (folder, tmp, *shared_git)]
    names = [str(entry.absolute()) for entry in private]
    denied = sorted({*names, *(_follow(name, roots)[1] for name in names)})
    rules, files = _protected(folder, tmp, shared_git)
    return {
        # An open localhost would let a command use every service of the user, the backend included.
        "network": {"allowedDomains": list(allowed_domains), "deniedDomains": [], "allowLocalBinding": False},
        "filesystem": {
            "denyRead": denied,
            "allowRead": [*(str(home / path) for path in _PUBLIC_SSH_FILES), str(attachments)],
            "allowWrite": [{"path": path, "literal": True} for path in roots],
            # The chat's folder can be the home folder, so the denied files are closed for writes too.
            "denyWrite": [
                *sorted({*denied, *rules, *map(os.path.expanduser, _RUNTIME_FOLDERS)}),
                *({"path": path, "literal": True} for path in sorted(files)),
            ],
        },
    }


def _mode(path: str, follow: bool = True) -> int:
    """Return the type and the rights of what is at a path, or 0 when nothing is there.

    Args:
        path: The path.
        follow: Whether a link counts as the place that it leads to.

    Raises:
        OSError: When an error hides whether something is there.
    """
    try:
        return os.stat(path, follow_symlinks=follow).st_mode  # noqa: PTH116
    except OSError as error:
        if error.errno in _MISSING:
            return 0
        raise


def _may_be(kind: Callable[[int], bool], path: str, follow: bool = True) -> bool:
    """Ask for the kind of a path. The answer is yes when an error hides it, so ask what a yes closes.

    Args:
        kind: The check of the mode, which is 0 when nothing is there.
        path: The path.
        follow: Whether a link counts as the place that it leads to.
    """
    try:
        return kind(_mode(path, follow))
    except OSError:
        return True


def _is_no_folder(mode: int) -> bool:
    """Tell whether a mode is of a file, of a link or of nothing.

    Args:
        mode: The mode.
    """
    return not stat.S_ISDIR(mode)


def _load(path: str) -> bytes:
    """Return what is in a git file, or nothing when there is no such file.

    Args:
        path: The file.

    Raises:
        OSError: When the file cannot be read, or when an error hides whether there is one.
    """
    try:
        # One open for the check and the read, so that no other file comes between them. A pipe must not block it.
        handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except PermissionError as error:
        # The user's own git can read a place that macOS closes only for this app, so only EACCES can mean nothing.
        if (error.errno == errno.EACCES and _follow(path)[2]) or not _may_be(stat.S_ISREG, path):
            return b""
        raise _unreadable(path, error) from error
    except OSError as error:
        if error.errno in _MISSING:
            return b""
        # No socket can be opened: macOS says EOPNOTSUPP, Linux says ENXIO. A file on a lost disk can say ENXIO too.
        if error.errno in (errno.EOPNOTSUPP, errno.ENXIO) and not _may_be(stat.S_ISREG, path):
            return b""
        raise
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return b""
        with os.fdopen(handle, "rb", closefd=False) as file:
            return file.read()
    finally:
        os.close(handle)


def _text(path: str) -> str:
    """Return the text of a git file that holds a path, or nothing when no path can hold it.

    Args:
        path: The file.
    """
    data = _load(path)
    return "" if b"\0" in data else os.fsdecode(data).strip()


def _worktree_common_dir(folder: Path) -> Path | None:
    """Return the git folder that a linked worktree shares with its main repository.

    Args:
        folder: The chat's folder, with no links in its path.

    Returns:
        The shared folder, or None when the chat's folder is not a linked worktree. The worktree's entry in
        the shared folder must name this folder too: a ``.git`` file alone could open any folder for writes.

    Raises:
        OSError: When a part of the way cannot be read.
    """
    place = f"{folder}/.git"
    _, git, common = _git_folders(place, [str(folder)])
    if git == place or os.path.dirname(git) != f"{common}/worktrees":  # noqa: PTH120
        return None
    back = os.path.join(git, _text(f"{git}/gitdir"))  # noqa: PTH118
    return Path(common) if _follow(back)[1] == place else None


def _closed_git_names(work_names: Sequence[str]) -> list[str]:
    """Build the patterns for each name in a git folder that starts as none of the work names.

    The runtime has no pattern for "all but", so each pattern takes the names that leave the work names at one
    letter. macOS compares them without case. A name that starts with another sign than a letter, a digit or _ stays
    open: git has none.

    Args:
        work_names: The starts of the names that stay open, in lower case. None is the start of another one.

    Returns:
        The patterns, relative to the git folder.
    """
    starts = sorted({name[:end] for name in work_names for end in range(len(name))})
    rules = []
    for start in starts:
        next_letters = {name[len(start)] for name in work_names if name.startswith(start)}
        # The letters between two next letters are one range: macOS refuses a rule with a long set.
        gaps = re.split(f"[{''.join(next_letters)}]", string.ascii_lowercase)
        ranges = "".join(f"{gap[0]}-{gap[-1]}" for gap in gaps if gap)
        rules.append(f"{start}[0-9_{ranges}]*")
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


def _unreadable(path: str, error: OSError) -> OSError:
    """Return the error for a place that cannot be read now, with the step that helps.

    Args:
        path: The place.
        error: Why it cannot be read. EPERM comes from macOS itself, and EACCES from the rights of the place.
    """
    step = "Try again, or run the command outside the sandbox."
    if error.errno == errno.EPERM:
        step = (
            "macOS does not let this app read it. Allow it in System Settings > Privacy & Security > Files and Folders "
            "(or Full Disk Access), or run the command outside the sandbox."
        )
    else:
        with contextlib.suppress(OSError):
            info = os.stat(path)  # noqa: PTH116
            rights = stat.S_IRUSR | (stat.S_IXUSR if stat.S_ISDIR(info.st_mode) else 0)
            if info.st_uid != os.getuid():
                step = (
                    "It belongs to another user. Ask the owner for the right to read it, remove the setting that "
                    "names it, or run the command outside the sandbox."
                )
            elif info.st_mode & rights != rights:
                step = "Give yourself the right to read it (chmod u+rwx) and try again."
    return OSError(f"{path} cannot be read, so the sandbox cannot protect what is in it. {step}")


def _check_hidden(path: str, error: OSError) -> None:
    """Stop when a command could open a place again that cannot be read now.

    A rule for the place is not enough: what it leads to stays unknown, and a command that still runs has no
    such rule. The place can be outside the chat's folder: a command of another chat can write there. A place of
    another user, or one that macOS itself closes, cannot be opened by a command.

    Args:
        path: The place.
        error: Why it cannot be read.

    Raises:
        OSError: When the place is not closed by macOS or by the rights of another user.
    """
    if error.errno not in (errno.EACCES, errno.EPERM):
        raise error
    # macOS itself answers EPERM for a folder that it closes.
    if error.errno == errno.EPERM:
        return
    try:
        info = os.lstat(path)
    except PermissionError:
        # The folder above gives no right to look into it.
        path = os.path.dirname(path)  # noqa: PTH120
        info = os.lstat(path)
    # When its own rights let this user in, the error came from a folder above, and a command can switch that one.
    rights = 0o5 if stat.S_ISDIR(info.st_mode) else 0o4
    if info.st_gid in os.getgroups():
        rights <<= 3
    if info.st_uid == os.getuid() or info.st_mode & rights == rights:
        raise _unreadable(path, error) from error


def _follow(path: str, roots: Collection[str] = ()) -> tuple[list[str], str, bool]:
    """Follow a path as macOS does, one name at a time.

    Args:
        path: An absolute path. Parts of it can be links, and can be missing.
        roots: The folders that a command may write in, which need no rule for a ``..`` after them.

    Returns:
        Each link on the way, at its own true place, the place where the path ends, or where the user's rights
        end, and whether they end there. A missing folder before a ``..`` counts as a link: a command could make
        a link there. For an existing one, a file in it that is closed anyway keeps the folder in place.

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
                _check_hidden(here, error)
                return links, here, True
            if ".." in parts and not _is_root(here, roots):
                links.append(here if _may_be(_is_no_folder, here) else f"{here}/.git")
            continue
        links.append(here)
        if len(links) == _MAX_LINKS:
            break
        parts += target.split("/")[::-1]
        here = "" if target.startswith("/") else here.rpartition("/")[0]
    return links, here or "/", False


class _Listing(NamedTuple):
    """The entries of one folder that the rules need."""

    folders: tuple[str, ...]
    links: tuple[str, ...]
    # The links and folders with a name from TOOL_PROJECT_FILES.
    tools: tuple[str, ...]
    git: bool
    bare: bool


# The entries of each folder on an APFS disk that did not change during the read, by its ``_version``.
_LISTINGS: dict[tuple[int, int, int], _Listing] = {}
# Windows gives no library for None, and raises TypeError.
_LIBC = None if IS_WINDOWS else ctypes.CDLL(None)


def _version(info: os.stat_result) -> tuple[int, int, int]:
    """Return what tells one state of a folder on an APFS disk from each other state and folder.

    Each change of the entries sets ``st_ctime``, and no program can set it back, as ``rsync`` does with ``st_mtime``.

    Args:
        info: What the disk says about the folder.
    """
    return info.st_dev, info.st_ino, info.st_ctime_ns


def _has_exact_times(handle: int) -> bool:
    """Tell whether two changes of a folder always give two times: only APFS is known to do that.

    HFS+ keeps whole seconds and exFAT steps of 10 ms. A server can have any step, also behind times that look exact,
    and a clock of its own, so the age of a time proves nothing there.

    Args:
        handle: The open folder.
    """
    if _LIBC is None:
        return False
    info = ctypes.create_string_buffer(4096)
    # f_fstypename in struct statfs of sys/mount.h.
    return _LIBC.fstatfs(handle, info) == 0 and info.raw[72:77] == b"apfs\0"


def _read_entries(handle: int) -> set[tuple[str, bool, bool]]:
    """Read the entries of an open folder once.

    Args:
        handle: The folder.

    Returns:
        The name of each entry, and whether it is a link or a folder.
    """
    with os.scandir(handle) as entries:
        return {(entry.name, entry.is_symlink(), entry.is_dir(follow_symlinks=False)) for entry in entries}


def _listing(entries: Iterable[tuple[str, bool, bool]]) -> _Listing:
    """Return what the rules need of the entries of a folder.

    Args:
        entries: As from :func:`_read_entries`.
    """
    folders, links, tools = [], [], []
    names = set()
    for entry, is_link, is_folder in entries:
        name = entry.casefold()
        # git reads HEAD from a file or a link.
        if name != "head" or not is_folder:
            names.add(name)
        if is_link:
            links.append(entry)
        elif name != ".git" and is_folder:
            folders.append(entry)
        else:
            continue
        if _TOOL_NAME.match(name):
            tools.append(entry)
    bare = "head" in names and "objects" in names
    return _Listing(tuple(folders), tuple(links), tuple(tools), ".git" in names, bare)


def _list(folder: str) -> _Listing | None:
    """Return the entries of a folder.

    One handle gives the version and the entries, so the entries always belong to the folder that they are kept for.
    One read can miss an entry that gets a new name during it. So a folder that changes is read again, and when it
    never becomes quiet, each entry that one of the reads saw counts. Only a quiet read is kept. Where the times are not
    exact, no read is known to be quiet.

    Args:
        folder: The path, with no links.

    Returns:
        The entries, or None when no folder is there.

    Raises:
        OSError: When the folder cannot be read.
    """
    try:
        if known := _LISTINGS.get(_version(os.lstat(folder))):
            return known
        handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno in _MISSING:
            return None
        raise
    try:
        exact = _has_exact_times(handle)
        seen = set()
        for _ in range(_MAX_READS):
            version = _version(os.fstat(handle))
            entries = _read_entries(handle)
            if exact and _version(os.fstat(handle)) == version:
                if len(_LISTINGS) >= _MAX_FOLDERS:
                    _LISTINGS.clear()
                listing = _LISTINGS[version] = _listing(entries)
                return listing
            seen |= entries
        return _listing(seen)
    finally:
        os.close(handle)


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
            links, path, _ = _follow(path, roots)
            paths.update(links, [path])
        # A name that leads to a folder above the project (a link to "..") protects nothing of its own.
        if path in searched or _is_root(path, roots) or _inside(roots[0], [path]):
            continue
        searched.add(path)
        _check_size(len(searched))
        try:
            entries = _list(path)
        except OSError as error:
            _check_hidden(path, error)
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


def _places(base: str, name: str) -> list[str]:
    """Return each path that a text of a git config can name: the only way from such a text to a path.

    git takes ``:(optional)`` before a path, ``~`` and ``~user``, and ``file://`` in a URL, each only for some keys.
    So the text as written counts too. ``%(prefix)/`` is the folder of git itself, where no command can write.

    Args:
        base: The folder of a relative name.
        name: The name. An empty one gives no path.
    """
    names = {name, name.removeprefix(":(optional)")}
    for text in list(names):
        if text.startswith("file://"):
            # git takes the text after // as the path, and curl leaves out the host.
            for rest in {text[7:], unquote(text[7:], errors="surrogateescape")}:
                names |= {f"/{rest}", f"/{rest.partition('/')[2]}"}
        elif text.startswith("~"):
            names.add(os.path.expanduser(text))  # noqa: PTH111 - Path.expanduser raises for an unknown user.
    return [os.path.join(base, text) for text in names if text]  # noqa: PTH118


def _config_values(files: Collection[str]) -> dict[str, list[tuple[str, str]]]:
    """Return each key of some git configs with its value, as git reads them.

    One git reads all files. It gets the text on its input and no repository, so no setting in it can start
    a program. A line of our own before each file tells them apart.

    Args:
        files: The config files. A missing one has no values.

    Returns:
        For each file, the keys as git writes them (``core.hookspath``) and the values.

    Raises:
        OSError: When a file cannot be read, or git does not read it.
    """
    texts = {file: text for file in files if (text := _load(file))}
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
            return values | {file: _config_values([file])[file] for file in order}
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


def _drop_text(pattern: re.Pattern[str], other: Callable[[re.Match[str]], str], command: str) -> str:
    """Replace the texts of sed or awk in a command, but not one that starts inside quotes: it can hide a command.

    Args:
        pattern: What finds the texts, each with its program.
        other: Gives what stands for a text.
        command: The command.
    """
    return pattern.sub(
        lambda match: match[0] if any(command.count(quote, 0, match.start()) % 2 for quote in "\"'") else other(match),
        command,
    )


def _split_command(command: str, is_piped: bool) -> list[tuple[bool, list[str]]] | None:
    """Split a command into its programs, each with its words and their quotes.

    Args:
        command: The command.
        is_piped: Whether the command itself can read from a pipe.

    Returns:
        For each program, whether it can read from a pipe, and its words. A group of commands after a pipe
        (``| (a; b)``, ``| while a; do b; done``) counts up to the end of the command. None for a command that this
        simple reading can get wrong: with an open quote, a comment, a text for the input of a program (``<<``) or a
        command in place of a file (``<(...)``).
    """
    programs: list[tuple[bool, list[str]]] = [(is_piped, [])]
    for match in _SHELL_TOKEN.finditer(command):
        sign, _, word, bad = match.groups()
        if bad or (word and (word.startswith("#") or "<<" in word)):
            return None
        is_after_pipe, words = programs[-1]
        if word:
            words.append(word)
        elif sign:
            if sign == "(" and words and words[-1].endswith(("<", ">")):
                return None
            # A pipe goes on after the end of its line.
            if sign == "\n" and not words:
                continue
            is_piped = is_piped or (is_after_pipe and (sign == "(" or not _GROUP_WORDS.isdisjoint(words)))
            programs.append((is_piped or sign in ("|", "|&"), []))
    return programs


def _is_harmless(command: str, names: set[str], is_piped: bool) -> bool:
    """Return whether no unknown text of a command can be a folder or a program.

    What comes out of a pipe is such a text for each program that is not known only to read.

    Args:
        command: The command, with ``_UNKNOWN`` and ``_DEFAULT`` for the texts that the app cannot know.
        names: Gets the names of the variables that a program can read and use as a folder.
        is_piped: Whether the command itself can read from a pipe.
    """
    programs = _split_command(command, is_piped)
    if programs is None or re.search(rf"[{_UNKNOWN}{_DEFAULT}][^\s/;|&()]*/", command):
        return False
    is_exported = re.search(r"\b(?:export|declare|typeset|set)\b", command)
    for is_after_pipe, words in programs:
        start = 0
        while start < len(words):
            word = words[start]
            if match := _ASSIGNMENT.fullmatch(word):
                # Without a program after it, only the command itself can use it, and there it is looked at.
                is_read = is_exported or (start + 1 < len(words) and not _PLAIN_VARIABLE.fullmatch(match[1]))
                if (is_read or _FOLDER_VARIABLE.search(match[1])) and re.search(f"[{_UNKNOWN}{_DEFAULT}]", word):
                    return False
            elif word not in _SHELL_WORDS:
                break
            start += 1
        program = words[start].strip("\"'") if start < len(words) else ""
        # The shell reads py\thon3, py''thon3 and pytho?3 as python3, which no later check knows.
        if program not in _READERS and re.search(r"\\[^ \t]|[?*\[]|[\w/$][\"']+\w", program):
            return False
        rest = " ".join(words[start + 1 :])
        name = _SYSTEM_PROGRAM.sub("", program).removeprefix(_DEFAULT)
        is_reader = (
            name in _READERS
            or (words[start + 1 : start + 2] and words[start + 1] in _READER_COMMANDS.get(name, ()))
            or (name == "sed" and not re.search("[\"']", rest))
        )
        starts = _READER_STARTS.get(name)
        is_reader = is_reader and not (starts and starts.search(re.sub(r"[\"'\\]", "", rest)))
        if not is_reader or name == "git":
            # The options of ssh have names too: -o ControlMaster=auto.
            names |= {*_NAMED_VALUE.findall(" ".join(words[:start] if name == "ssh" else words))}
        if not is_reader and program:
            # A pipe in a word is in quotes: a command for another shell.
            if is_after_pipe or "|" in rest or _UNKNOWN in program + rest or _DEFAULT in name + rest:
                return False
            if _STARTER.fullmatch(name) and program.startswith(_DEFAULT):
                return False
    return True


def _find_folder_words(command: str) -> tuple[bool, set[str]]:
    """Find which words of a command it can use as a folder, as ``D=tools; $D/x`` does.

    A text that the app cannot know counts as a folder or a program, but for the few uses that start nothing.

    Args:
        command: The command, as git gives it to the shell.

    Returns:
        Whether each word can be one, and else the names of the variables whose value can be one.
    """
    text = _drop_text(_AWK_TEXT, lambda match: f"cat {match[1]} {_UNKNOWN}", command)
    own_names = {name for names in _SET_NAME.findall(text) for name in names}
    names = {*_USED_NAME.findall(command)}
    # The words that git adds are no words of the command.
    is_from_git = is_zero_from_git = True
    while match := _FUNCTION.fullmatch(text) or _SHELL_TEXT.fullmatch(text):
        if match.re is _FUNCTION:
            text = match[2]
            is_from_git = is_from_git and not re.search(rf"(?<![\w-]){match[1]}(?![\w-])", text)
        else:
            text = match[1] or match[2] or ""
            is_zero_from_git = is_zero_from_git and not (match[3] or "").strip("-")
    is_from_git = is_from_git and not _GIVES_WORDS.search(text)

    def git_sign(match: re.Match[str]) -> str:
        """Return a dot for ``$1`` when git gives it, and else the sign for an unknown text."""
        return "." if is_from_git and (is_zero_from_git or "0" not in match[0]) else _UNKNOWN

    def variable(match: re.Match[str]) -> str:
        """Return a dot for a variable that the command does not set, and its other word for ``${X:-word}``."""
        if (match[1] or match[2]) in own_names:
            return _UNKNOWN
        word = match[3] or ""
        # A default with a slash is closed as a path, when all of it is known. It can also be the program.
        if "/" in word:
            if _UNKNOWN in word or _DEFAULT in word:
                return _UNKNOWN
            programs = (part.rpartition("/")[2] for part in re.split(r"[\s\"']+", word))
            return next((_DEFAULT + program for program in programs if _STARTER.fullmatch(program)), ".")
        word = word.strip(f"\"'{_DEFAULT}")
        return _DEFAULT + re.sub(r"\s", _UNKNOWN, word) if word.strip(".:") else "."

    text = re.sub(
        r"\$[#?$!-](?![\w{])", ".", _QUOTED.sub(lambda part: part[1] or _NUMBERED_WORD.sub(git_sign, part[0]), text)
    )
    is_harmless = not _NEW_READER.search(command) and not ("PAGER=" in command and "|" in command)

    def inner(match: re.Match[str]) -> str:
        """Return what stands for the output of a command."""
        nonlocal is_harmless
        inside = match[1] or match[2] or ""
        if full := _FULL_PATH.fullmatch(inside):
            return _DEFAULT + full[1] if full[1] else "."
        is_harmless = is_harmless and _is_harmless(
            inside, names, "|" in match.string[: match.start()].replace("||", "")
        )
        return _UNKNOWN

    for _ in range(_MAX_COMMAND_LEVELS):
        before, text = text, re.sub(r"\$\(\([^()$`]*\)\)", ".", _VARIABLE.sub(variable, text))
        text = _INNER_COMMAND.sub(inner, _BRACES.sub(_UNKNOWN, text))
        # The next pass reads the variables that are left: ${X:-${Y:-word}}.
        text = re.sub(r"\$\{[^{}$`]*\}", lambda match: match[0] if _VARIABLE.fullmatch(match[0]) else _UNKNOWN, text)
        if text == before:
            break
    is_harmless = is_harmless and not re.search(r"\$[({@*\w]|`", text) and _is_harmless(text, names, False)
    return not is_harmless, names


@functools.lru_cache(maxsize=4096)
def _value_words(value: str, is_command: bool) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """Return the texts in a git value that can be paths.

    Args:
        value: The value. A leading ! is git's sign for a shell command.
        is_command: Whether the key holds a command, so that the first word is a program.

    Returns:
        The words as sh reads them, the words of each word (``sh -c`` takes a command) and the whole value. A
        variable or a substitution counts as the current folder, and as nothing. Then the other parts of the
        value: they find a file also when no shell can read the value. Then the paths in lists of folders, and
        last the texts that are a folder only when one is there: the value of a variable for folders, and each
        part of a value that no shell can read or that makes a path out of its words.

    Raises:
        OSError: When the value is too complex.
    """
    words: set[str] = set()
    command = _drop_text(_SED, lambda match: _SED_TEXT.sub(" ", match[0]), value.strip().removeprefix("!"))
    todo = [command]
    is_sure = True
    work = 0
    while todo:
        text = todo.pop()
        if text in words:
            continue
        work += len(text)
        if work > _MAX_VALUE_WORK:
            raise OSError(f"a git setting is too complex to protect the programs in it: {value[:60]}...")
        words.add(text)
        todo += [_SHELL_EXPANSION.sub(".", text), _SHELL_EXPANSION.sub("", text), text.partition("=")[2]]
        todo.append(_LIST_SIGN.sub(_CUT, _PATH_START.sub(".", text)))
        lexer = shlex.shlex(text.replace("`", " "), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        # An open quote ends the words here. The other parts still have the files in such a value.
        try:
            todo += list(lexer)
        except ValueError:
            is_sure = is_sure and text != command
    is_any, names = _find_folder_words(command)
    # Only the first file counts, so that this stays one pass.
    if written := _WRITES_FILE.search(command):
        is_any = is_any or _NEXT_COMMAND.search(command, written.end()) is not None
    is_sure = is_sure and not is_any
    pieces = [piece.span() for piece in _VALUE_PIECE.finditer(value)]
    texts = {
        (start, end): value[start:end].replace("\\", "")
        for at, (start, _) in enumerate(pieces)
        for _, end in pieces[at : at + _MAX_PATH_PIECES]
    }
    lists: set[str] = set()
    no_folders = set()
    if not _KEEPS_DOLLAR.search(value):
        no_folders = {match.span(match.lastindex or 0) for match in _NO_FOLDER.finditer(value)}
    if is_command and (first := _FIRST_WORD.match(value)):
        no_folders.add(first.span(1))
    folders = set() if is_sure else {text for span, text in texts.items() if span not in no_folders}
    for word in words:
        name, text = match.groups() if (match := _ASSIGNMENT.fullmatch(word)) else ("", word)
        for part in re.split(f"[:{_CUT}]", text):
            if "/" in part or name.endswith("PATH"):
                lists.add(part)
            elif _FOLDER_VARIABLE.search(name) or name in names or (not is_sure and (name or _CUT in word)):
                folders.add(part)
    return (
        frozenset(word for word in words if _CUT not in word),
        frozenset(texts.values()),
        frozenset(lists),
        frozenset(folders),
    )


def _key_kind(key: str) -> str:
    """Return what the value of a git key holds, one of the kinds in ``_GIT_KEYS``, or "" for an unknown key.

    Args:
        key: The key as git prints it. Only the name between the section and the last name keeps its case.
    """
    # fetch.fsck.<message> and receive.fsck.<message> are as fsck.<message>.
    key = re.sub(r"^(?:fetch|receive)\.(?=fsck\.)", "", key)
    section, name = key.partition(".")[0], key.rpartition(".")[2]
    return _GIT_KEYS.get(f"{section}.{name}", _GIT_KEYS.get(f"{section}.*", ""))


def _is_of_another_tool(key: str) -> bool:
    """Return whether git never reads a key, and the key does not say that it holds a folder.

    No key of git has a hyphen in its last name, but for ``extensions.noop-v1``.

    Args:
        key: The key, or "" for a text that git gives to a program.
    """
    section, name = key.partition(".")[0], key.rpartition(".")[2]
    return bool(key) and (section not in _GIT_SECTIONS or "-" in name) and not _FOLDER_KEY.search(name)


def _rename_git_tool_variables(value: str) -> str:
    """Return the command of a merge or diff tool with other names for the variables that git sets.

    The Mac disk ignores case, so ``BASE`` in ``$BASE`` would name the folder ``base``. A name that the command also
    uses as a word (``for BASE in``, ``'$BASE' | tr -d '$'``) stays.

    Args:
        value: The command.
    """
    for name in _GIT_TOOL_VARIABLES:
        if not re.search(rf"(?<![^'\\]\$)(?<![^'\\]\$\{{)\b{name}\b(?!=)", value):
            value = re.sub(rf"\b{name}\b", f"_{name}_", value)
    return value


def _named_places(key: str, value: str, worktree: str) -> list[str]:
    """Return the places that a value of a git config can start or load.

    The key decides, never the look of the value: ``d:e/x.sh`` is a program for one key and a ref for another. A key
    that is not in ``_GIT_KEYS`` belongs to another tool or to a newer git. Its value can be a program, or a folder that
    holds programs. Only a plain word closes nothing when nothing is there, or when another tool has the key and there
    is a folder: it is a word like ``true`` or ``main``.

    Args:
        key: The key.
        value: The value.
        worktree: The folder that git starts its programs in.

    Returns:
        Nothing for a key that holds data. Else each existing file whose path is in the value. Also each word that
        looks like a path to a missing file, which a command could make, and but for an alias each folder in it
        (``x ./tools``). After an interpreter, each word: which one it starts depends on its options. A place that
        cannot be read counts too: ``_every_path`` decides about it.
    """
    kind = _key_kind(key)
    if kind in ("data", "branch"):
        return []
    if _TOOL_KEY.fullmatch(key):
        value = _rename_git_tool_variables(value)
    words, parts, lists, folders = _value_words(
        _HOME_VARIABLE.sub(lambda _: str(Path.home()), value), kind == "program"
    )
    paths = {word for word in words if re.search(r"[/.]", word)}
    places = [place for text in words | parts for place in _places(worktree, text) if _may_be(stat.S_ISREG, place)]
    if not kind and not _is_of_another_tool(key):
        folders |= {value}
    # The user starts an alias by its name.
    if kind != "alias":
        paths |= lists
        places += [place for text in folders for place in _places(worktree, text) if _may_be(bool, place)]
    if kind != "alias" and (match := _INTERPRETER.search(value)):
        later = {*re.split(r"[\s\"';|&]+", match[1]), *_VALUE_PIECE.findall(match[1])}
        places += [place for word in later for place in _places(worktree, word)]
    for word in paths:
        places += [place for place in _places(worktree, word) if kind != "alias" or _may_be(_is_no_folder, place)]
    # The repository itself, or a folder above it: "run .", or a variable. Normal work there goes on.
    own = f"{worktree}/."
    return [place for place in places if not _inside(own, [os.path.normpath(place)])]


def _head(folder: str) -> str:
    """Return the place that keeps a folder from becoming a git repository.

    git takes a folder with HEAD, objects and refs for a repository, also with no .git in it. HEAD is no folder there,
    and the rule for a name in such a folder keeps the folder in place.

    Args:
        folder: The folder. It can be missing.
    """
    return f"{folder}/HEAD" if _may_be(_is_no_folder, f"{folder}/HEAD", follow=False) else f"{folder}/HEAD/.git"


def _repository(place: str, roots: Sequence[str]) -> tuple[list[str], set[tuple[str, str]]]:
    """Return what git reads as control in a repository that a git config names.

    Only that is closed, also when no repository is there yet: work in the other files of the folder goes on.

    Args:
        place: The path. git also looks at it with ``.git`` behind it, and at the ``.git`` in both.
        roots: The folders that a command may write in.

    Returns:
        The places to close, and the configs, each with the folder that git starts its programs in.

    Raises:
        OSError: When a part of the way cannot be read.
    """
    places: list[str] = []
    configs = set()
    place = place.rstrip("/")
    for name in (place, f"{place}.git", f"{place}/.git", f"{place}.git/.git"):
        links, *gits = _git_folders(name, roots)
        places += links
        if _may_be(stat.S_ISREG, name):
            # It can name the git folder.
            places.append(name)
        for git in set(gits):
            # git starts the programs in the folder of a .git, and in a bare repository itself.
            worktrees = {folder.removesuffix("/.git") or "/" for folder in (name, git)}
            configs |= {(f"{git}/{file}", tree) for file in ("config", "config.worktree") for tree in worktrees}
            # The rules for .git close these names already. A checkout writes the HEAD there.
            if ".git" in _key(git).split("/"):
                continue
            places.append(_head(git))
            if _may_be(lambda mode: bool(mode) and _is_no_folder(mode), f"{git}/HEAD", follow=False):
                # A file or a link: the rest of the repository can be there, or a command can add it.
                places += [f"{git}/{file}" for file in _GIT_FILES]
    return places, configs


def _env_values() -> list[tuple[str, str]]:
    """Return the settings that git takes from the app's environment, with the keys as git writes them."""
    values = []
    for name, key in os.environ.items():
        if name.startswith("GIT_CONFIG_KEY_"):
            section, _, rest = key.partition(".")
            middle, dot, last = rest.rpartition(".")
            value = os.environ.get(name.replace("KEY", "VALUE"), "")
            values.append((f"{section.lower()}.{middle}{dot}{last.lower()}", value))
    return values


def _url_paths(url: str, worktree: str) -> list[str]:
    """Return the paths on this Mac that a URL of a repository can name.

    Args:
        url: A path, a URL, or ``host:path`` of ssh.
        worktree: The folder that git runs in.
    """
    # git takes a text with a colon before each slash for a host.
    if not re.match(r"[^/]*:", url):
        return _places(worktree, url)
    # The host can be this Mac: file:///path, ssh://localhost/path, localhost:path. ssh starts in the home folder, and ~
    # also counts after a slash.
    path = re.sub(r"^(?:[^/:]+://[^/]*|[^/]*:)(?:/(?=~))?", "", url)
    return [
        place for text in {path, unquote(path, errors="surrogateescape")} for place in _places(str(Path.home()), text)
    ]


def _url_places(
    urls: Iterable[tuple[str, str, str, str]],
    rewrites: Collection[tuple[str, str]],
    remotes: Collection[tuple[str, str]],
    helpers: Collection[str],
    places: list[str],
    roots: Sequence[str],
) -> set[tuple[str, str]]:
    """Add what some git configs name as repositories to the places.

    Args:
        urls: Each config file, the key, the path or URL, and the folder that git runs in.
        rewrites: Each new start of a URL, and the start that it replaces.
        remotes: The folder that git runs in and the name of each remote for which git always sees a URL there.
        helpers: The remotes whose URL goes to a program.
        places: The list that gets the places.
        roots: The folders that a command may write in.

    Returns:
        The configs of the repositories, each with the folder that git starts its programs in.

    Raises:
        OSError: When a part of the way to a repository cannot be read.
    """
    configs = set()
    for config, key, value, worktree in urls:
        found = len(places)
        is_path = _key_kind(key) == "repository"
        is_name = not is_path and not key.endswith("url") and (worktree, value) in remotes
        for url in {value, *(new + value.removeprefix(old) for new, old in rewrites if value.startswith(old))}:
            if not is_path and (helper := _URL_HELPER.match(url)):
                places += _named_places("", url[helper.end() :], worktree)
                continue
            if key.rpartition(".")[0].partition(".")[2] in helpers:
                # Also a repository: git may not read the config that names the program.
                places += _named_places("", url, worktree)
            if url != "." and not is_name:
                for place in _places(worktree, url) if is_path else _url_paths(url, worktree):
                    more, its_configs = _repository(place, roots)
                    places += more
                    configs |= its_configs
        if any(place.startswith(f"{worktree}/") for place in places[found:]):
            # As in _config_places: the path can be relative.
            places.append(config)
    return configs


def _config_places(configs: Iterable[tuple[str, str]], roots: Sequence[str], shared: Collection[str] = ()) -> list[str]:
    """List what some git configs name: hooks, programs and other config files.

    Args:
        configs: Each config file, with the folder that git starts its programs in.
        roots: The folders that a command may write in.
        shared: The configs that belong to no repository. git can run without them.

    Returns:
        Absolute paths for :func:`_every_path`.

    Raises:
        OSError: When a config cannot be read, or one of the folders is itself a hooks folder.
    """
    places: list[str] = []
    seen: set[tuple[str, str]] = set()
    urls: set[tuple[str, str, str, str]] = set()
    rewrites: set[tuple[str, str]] = set()
    # The remotes with a URL, each with its worktree, those with an empty one, which removes the URLs before it, and
    # those with a program of their own for it.
    remotes: set[tuple[str, str]] = set()
    empty: set[str] = set()
    helpers: set[str] = set()
    # The configs that git does not always read. The name of a remote there can be a path for git. Not asked from git:
    # its answer changes with the branch and the environment, and it takes one process for each repository.
    unsure = set(shared)
    level = set(configs)
    depth = 0
    while level := level - seen:
        if depth > _MAX_INCLUDE_LEVELS:
            raise OSError(
                f"the git settings of the folder have more than {_MAX_INCLUDE_LEVELS} levels of includes and repositories"
            )
        depth += 1
        seen |= level
        values = _config_values({config for config, _ in level}) | {_ENV_CONFIG: _env_values()}
        includes = set()
        for config, worktree in level:
            found = len(places)
            folder = os.path.dirname(config)  # noqa: PTH120
            # git reads config.worktree in one worktree only, and only with extensions.worktreeConfig.
            is_sure = config not in unsure and not config.endswith("/config.worktree")
            for key, value in values[config]:
                kind = _key_kind(key)
                middle = key.partition(".")[2].rpartition(".")[0]
                if kind == "include":
                    # Also with a condition that is false now: a checkout can make it true. git takes the folder
                    # of the path as written, not of a link's target.
                    for base, name in map(os.path.split, _places(folder, value)):
                        places.append(f"{base}/{name}")
                        file = f"{_follow(base, roots)[1]}/{name}"
                        includes.add((file, worktree))
                        if not is_sure or key.startswith("includeif."):
                            unsure.add(file)
                elif key == "core.worktree":
                    # git starts the programs there, so read this config once more for that folder.
                    includes |= {(config, _follow(place, roots)[1]) for place in _places(folder, value)}
                elif kind == "hooks":
                    hooks = _places(worktree, value)
                    if any(_is_root(_follow(place, roots)[1], roots) for place in hooks):
                        raise OSError(f"git runs hooks from this folder itself ({config}: {key})")
                    places += hooks
                elif kind == "rewrite":
                    rewrites.add((middle, value))
                    urls.add((config, key, middle, worktree))
                elif kind in ("repository", "url"):
                    names = value.split() if key.startswith("remotes.") else [value]
                    urls |= {(config, key, name, worktree) for name in names}
                    if key == f"remote.{middle}.url":
                        if not value:
                            empty.add(middle)
                        elif is_sure and not middle.startswith("/"):
                            remotes.add((worktree, middle))
                else:
                    places += _named_places(key, value, worktree)
                    if key == f"remote.{middle}.vcs":
                        helpers.add(middle)
            if len(places) > found:
                # A repository that a command moves would find its programs in another place.
                places.append(config)
        level = includes - seen
        if not level:
            # Now each rewrite and each remote is known. git also uses the config of a repository that it enters.
            names = {(tree, name) for tree, name in remotes if name not in empty}
            level = _url_places(urls, rewrites, names, helpers, places, roots)
            urls.clear()
    return places


def _git_folders(place: str, roots: Sequence[str]) -> tuple[list[str], str, str]:
    """Find the git folder of a repository.

    Args:
        place: The ``.git`` of the repository: a folder, a link, or a file that names the folder.
        roots: The folders that a command may write in.

    Returns:
        The links on the way, the git folder, and the folder that has its config and hooks. They differ in a
        linked worktree.

    Raises:
        OSError: When a part of the way cannot be read.
    """
    links, git, _ = _follow(place, roots)
    if (text := _text(git)).startswith("gitdir:"):
        more, git, _ = _follow(os.path.join(os.path.dirname(place), text.removeprefix("gitdir:").strip()), roots)  # noqa: PTH118, PTH120
        links += more
    more, common, _ = _follow(os.path.join(git, _text(f"{git}/commondir")), roots)  # noqa: PTH118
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
            _check_hidden(path, error)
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


def _user_configs(home: str) -> list[str]:
    """Return the git configs that count in each repository, from the usual places and from the app's environment.

    Args:
        home: The home folder.
    """
    named = [os.environ.get(name) for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")]
    if folder := os.environ.get("XDG_CONFIG_HOME"):
        named.append(f"{folder}/git/config")
    usual = (f"{home}/.gitconfig", f"{home}/.config/git/config", *_SYSTEM_CONFIGS, _ENV_CONFIG)
    return [*usual, *filter(None, named)]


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
    home = str(Path.home().resolve(strict=True))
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
    known += [f"{home}/{name}" for name in _TOOL_NAMES]
    named: list[str] = []
    configs = [(f"{entry}/config.worktree", top) for git in shared_git for entry in _worktree_entries(git)]
    rules.append(_head(top))
    worktrees = set(bare)
    for repository in bare:
        # git starts the programs of a bare repository in it.
        configs += [(f"{repository}/{name}", repository) for name in ("config", "config.worktree")]
        rules += [f"{repository}/{name}" for name in _GIT_FILES]
        known += [f"{repository}/{name}" for name in _GIT_FILES]
    if top in bare:
        rules += [f"{top}/modules", f"{top}/worktrees"]
    # A repository above the chat's folder can name programs in it.
    above = [place for parent in folder.parents if _may_be(bool, place := str(parent / ".git"), follow=False)]
    for place in [f"{top}/.git", *above, *gits]:
        worktree = place.removesuffix("/.git") or "/"
        links, git, common = _git_folders(place, roots)
        named += links
        if _may_be(_is_no_folder, place):
            # This file names the git folder, and so does one that a command makes. A link is in named.
            rules.append(place)
        for part in {git, common}:
            known += [f"{part}/{name}" for name in _GIT_FILES]
            configs += [(f"{part}/{name}", worktree) for name in ("config", "config.worktree")]
            if _inside(part, [top]) and os.path.basename(part) != ".git":  # noqa: PTH119
                # A git folder with another name, which the rule for .git does not cover.
                rules += [f"{part}/{name}" for name in _GIT_FILES]
        if worktree == top and _inside(git, [top]) and _may_be(stat.S_ISDIR, git):
            rules += _git_rules(Path(git), shared=False)
        worktrees.add(worktree)
    shared: set[str] = set()
    for config in _user_configs(home):
        # git finds a relative one from the folder that it runs in.
        files = {worktree: os.path.join(worktree, config) for worktree in worktrees}  # noqa: PTH118
        named += files.values()
        shared.update(files.values())
        configs += [(file, worktree) for worktree, file in files.items()]
    named += _config_places(configs, roots, shared)
    files = _every_path(known, roots, not in_home)
    files -= {name for name in known if not _may_be(stat.S_ISLNK, name, follow=False)}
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
    try:
        os.utime(target)
    except FileNotFoundError:
        # mkstemp gives mode 0600, and the rename shows no half-written file to a parallel command.
        handle, name = tempfile.mkstemp(dir=folder)
        with os.fdopen(handle, "w") as out:
            out.write(text)
        Path(name).replace(target)
    oldest = time.time() - _SETTINGS_MAX_AGE_S
    for file in folder.iterdir():
        # A parallel command can take a file away or rename it here.
        with contextlib.suppress(FileNotFoundError):
            if file.stat().st_mtime < oldest:
                file.unlink()
    return target
