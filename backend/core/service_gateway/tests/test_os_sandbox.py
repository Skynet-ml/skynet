"""Tests for the OS sandbox around the commands of a Mac chat.

The tests that start the real runtime need its launcher in ``SKYNET_TEST_SANDBOX_RUNTIME``: a script
that runs the ``dist/cli.js`` of the version that ``desktop/sandbox-runtime`` pins. They start no vendor CLI.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import http.server
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import dspy
import pytest

from core.config import settings
from core.local.chat_providers.registry import PROVIDERS
from core.service_gateway.agents import host_shell, os_sandbox
from core.service_gateway.agents.host_shell import (
    COMMAND_SANDBOX_PROMPT,
    HostCommandRunner,
    host_shell_tools,
    runs_in_sandbox,
)

RUNTIME = os.environ.get("SKYNET_TEST_SANDBOX_RUNTIME", "")
on_mac = pytest.mark.skipif(sys.platform != "darwin" or not Path("/bin/zsh").exists(), reason="needs macOS zsh")
real = pytest.mark.skipif(sys.platform != "darwin" or not RUNTIME, reason="needs the sandbox runtime on a Mac")

# Prints the settings that it gets, then runs the command with no sandbox.
FAKE_RUNTIME = '#!/bin/sh\necho "SANDBOXED"\ncp "$2" "$(dirname "$0")/seen.json"\nshift 3\nexec "$@"\n'


class Chat:
    """One Mac chat with a picked folder, a home and an app data folder."""

    def __init__(self, root: Path) -> None:
        """Make the folders and their files.

        Args:
            root: A temporary folder.
        """
        self.root = root
        self.folder = root / "project"
        self.home = root / "home"
        self.state = root / "data" / "local"
        self.attachments = self.state / "chat-workspaces" / "c1" / "attachments"
        for path in (self.folder, self.home / ".ssh", self.attachments):
            path.mkdir(parents=True)
        (self.home / ".ssh" / "id_test").write_text("PRIVATE-KEY")
        (self.home / ".ssh" / "id_test.pub").write_text("PUBLIC-KEY")
        (self.attachments / "a.txt").write_text("ATTACHED")
        (root / "data" / "secrets.json").write_text("BACKEND-TOKEN")
        self.runner = HostCommandRunner(self.folder)

    def tool(self, sandbox: bool = True) -> dspy.Tool:
        """Return the chat's exec_command tool.

        Args:
            sandbox: Whether the command sandbox is on.
        """
        return host_shell_tools(self.runner, sandbox_attachments=self.attachments if sandbox else None)[0]

    def run(self, cmd: str, **kwargs: object) -> str:
        """Run one command through the tool with the sandbox on.

        Args:
            cmd: The shell command.
            **kwargs: The tool's other arguments.
        """
        return asyncio.run(self.tool().acall(cmd=cmd, yield_time_ms=30000, **kwargs))


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Iterator[Chat]:
    """Make a chat, and end its commands after the test.

    Args:
        monkeypatch: Pytest's patcher.
    """
    # The runtime's socket path must stay short, and pytest's own temporary folder is too deep for it.
    root = Path(tempfile.mkdtemp(prefix="skysb-")).resolve()
    made = Chat(root)
    (root / "tmp").mkdir()
    monkeypatch.setattr(settings, "local_state_dir", str(made.state))
    monkeypatch.setattr(tempfile, "tempdir", str(root / "tmp"))
    monkeypatch.setenv("TMPDIR", str(root / "tmp"))
    monkeypatch.setenv("HOME", str(made.home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    for name in [name for name in os.environ if name == "XDG_CONFIG_HOME" or name.startswith("GIT_CONFIG")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("APP_SECRETS_FILE", str(root / "data" / "secrets.json"))
    monkeypatch.setenv(os_sandbox.SANDBOX_RUNTIME_ENV, RUNTIME)
    yield made
    # A test's patch of a disk call must not stop the clean-up.
    monkeypatch.undo()
    made.runner.close()
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def fake(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a fake runtime in the chat's app.

    Args:
        chat: The chat.
        monkeypatch: Pytest's patcher.

    Returns:
        The file that holds the settings of the last start.
    """
    launcher = chat.root / "fake-runtime"
    launcher.write_text(FAKE_RUNTIME)
    launcher.chmod(0o755)
    monkeypatch.setenv(os_sandbox.SANDBOX_RUNTIME_ENV, str(launcher))
    return chat.root / "seen.json"


def test_the_tool_has_the_sandbox_arguments_only_with_the_sandbox_on(chat: Chat) -> None:
    """Check that a chat without the setting keeps its old tool."""
    assert {"allowed_domains", "unsandboxed"} <= set(chat.tool().args or {})
    assert not {"allowed_domains", "unsandboxed"} & set(chat.tool(sandbox=False).args or {})


@on_mac
def test_a_command_runs_through_the_runtime_with_the_rules(chat: Chat, fake: Path) -> None:
    """Check the rules of one command, and that the model's hosts are the only hosts."""
    assert "SANDBOXED" in chat.run("true", allowed_domains=["example.com"])
    seen = json.loads(fake.read_text())
    assert seen["network"]["allowedDomains"] == ["example.com"]
    files = seen["filesystem"]
    assert str(chat.state) in files["denyRead"]
    assert str(chat.root / "data") in files["denyRead"]
    assert str(chat.home / ".ssh") in files["denyRead"]
    assert set(files["denyWrite"]) > set(files["denyRead"])
    assert files["allowWrite"][0]["path"] == str(chat.folder)


@on_mac
def test_an_unsandboxed_call_skips_the_runtime(chat: Chat, fake: Path) -> None:
    """Check the escape hatch: the call's own argument runs the command without the sandbox."""
    assert "SANDBOXED" not in chat.run("touch made", unsandboxed=True)
    assert (chat.folder / "made").exists()
    assert not fake.exists()


@on_mac
@pytest.mark.parametrize("launcher", ["", "/nonexistent/runtime"])
def test_a_missing_runtime_runs_nothing(chat: Chat, monkeypatch: pytest.MonkeyPatch, launcher: str) -> None:
    """Check that a command never runs unprotected when the sandbox cannot start."""
    monkeypatch.setenv(os_sandbox.SANDBOX_RUNTIME_ENV, launcher)
    result = chat.run("touch made")
    assert "did not run" in result
    assert "Tell the user" in result
    assert not (chat.folder / "made").exists()


@on_mac
@pytest.mark.parametrize(
    ("owner", "name", "value", "reason"),
    [
        (os_sandbox, "SANDBOX_EXEC", Path("/nonexistent/sandbox-exec"), "no macOS sandbox-exec"),
        (settings, "local_state_dir", "", "no data folder"),
    ],
)
def test_a_machine_that_cannot_start_the_sandbox_runs_nothing(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, fake: Path, owner: object, name: str, value: object, reason: str
) -> None:
    """Check that each missing part stops the command with its own reason."""
    monkeypatch.setattr(owner, name, value)
    assert reason in chat.run("touch made")
    assert not (chat.folder / "made").exists()


@on_mac
def test_a_linked_temporary_folder_runs_nothing(chat: Chat, fake: Path) -> None:
    """Check that a link in place of the temporary folder cannot open another folder for writes."""
    (chat.root / "tmp" / f"skynet-sandbox-{os.getuid()}").symlink_to(chat.home)
    assert "not a private folder" in chat.run("touch made")
    assert not (chat.folder / "made").exists()


@real
def test_files_follow_the_rules_also_in_child_processes(chat: Chat) -> None:
    """Check writes and reads, from the shell, a child process and a background process."""
    out = chat.root / "outside"
    result = chat.run(
        f"echo a > in.txt; echo b > {out}1; /bin/sh -c 'echo c > {out}2'; (echo d > {out}3) & wait; "
        f"cat ~/.ssh/id_test; /bin/sh -c 'cat {chat.root}/data/secrets.json'; cat ~/.ssh/id_test.pub; "
        f"ls {chat.state}/os-sandbox; cat {chat.attachments}/a.txt; echo t > $TMPDIR/t && echo TMP-OK"
    )
    assert (chat.folder / "in.txt").read_text() == "a\n"
    assert not list(chat.root.glob("outside*"))
    assert "PRIVATE-KEY" not in result
    assert "BACKEND-TOKEN" not in result
    assert ".json\n" not in result.replace("secrets.json", "")
    assert "PUBLIC-KEY" in result
    assert "ATTACHED" in result
    assert "TMP-OK" in result


@real
def test_an_unnamed_host_is_not_reachable(chat: Chat) -> None:
    """Check that the proxy refuses the host and that no direct connection works, also in the background."""
    result = chat.run(
        "curl -s -o /dev/null -m 10 -w 'proxy=%{http_code}\\n' http://example.com; "
        "(curl -s --noproxy '*' -m 10 http://1.1.1.1; echo direct=$?) & wait"
    )
    assert "proxy=403" in result
    assert re.search(r"direct=[1-9]", result)


@on_mac
@pytest.mark.parametrize("host", ["*", "*.com", "", "https://github.com", "localhost", "127.0.0.1", "a.com\n"])
def test_a_bad_host_runs_nothing(chat: Chat, fake: Path, host: str) -> None:
    """Check that a wrong host gives one short sentence with the host and an example."""
    result = chat.run("touch made", allowed_domains=["github.com", host])
    assert repr(host) in result
    assert "such as github.com" in result
    assert "settings" not in result
    assert not (chat.folder / "made").exists()


@on_mac
@pytest.mark.parametrize("host", ["github.com", "*.example.com", "a-b.example.co.uk", "xn--p1b.example"])
def test_a_good_host_runs(chat: Chat, fake: Path, host: str) -> None:
    """Check that the host check lets normal names through."""
    chat.run("touch made", allowed_domains=[host])
    assert (chat.folder / "made").exists()


@real
def test_common_developer_work_runs(chat: Chat) -> None:
    """Check git, a heredoc and an exit code inside the sandbox."""
    assert "exited with code 0" in chat.run("git init -q .", unsandboxed=True)
    result = chat.run(
        "cat > app.py <<'X'\n"
        "print('script ok')\n"
        "X\n"
        "/usr/bin/python3 app.py; git add app.py; git -c user.name=a -c user.email=a@b.c commit -qm x; "
        "echo commits=$(git rev-list --count HEAD); exit 7"
    )
    assert "script ok" in result
    assert "commits=1" in result
    assert "exited with code 7" in result


GIT = "git -c user.name=a -c user.email=a@b.c"
# Every one of these runs or is obeyed later by a program outside the sandbox.
PROTECTED = [
    ".git/hooks/pre-commit",
    ".git/config",
    ".git/commondir",
    ".git/config.worktree",
    ".zshenv",
    ".zshrc",
    ".zlogin",
    ".bash_login",
    ".envrc",
    ".husky/pre-commit",
    ".vscode/tasks.json",
    ".mcp.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/hooks/a.sh",
    ".codex/config.toml",
    ".cursor/mcp.json",
    ".gemini/settings.json",
    ".git/info/attributes",
    ".git/modules/m/config",
    ".git/rebase-merge/git-rebase-todo",
    ".git/rebase-apply/x",
    ".git/sequencer/todo",
    ".opencode/plugins/x.js",
    ".opencode/plugin/x.js",
    ".opencode/opencode.json",
    "opencode.json",
    "opencode.jsonc",
    ".pi/settings.json",
    ".pi/extensions/x.ts",
    ".kiro/hooks/x.json",
    ".kiro/settings/mcp.json",
    ".muse/hooks.json",
    ".agents/hooks.json",
    ".factory/hooks.json",
    ".github/hooks/x.json",
    ".github/copilot/settings.json",
    ".github/mcp.json",
    ".zed/tasks.json",
    ".devcontainer/devcontainer.json",
    "x.code-workspace",
    "mise.toml",
]


def _tree(folder: Path) -> dict[str, str]:
    """Return each file below a folder with its text, without git's own data files.

    Args:
        folder: The folder.
    """
    return {
        str(path.relative_to(folder)): path.read_text(errors="replace")
        for path in folder.rglob("*")
        if path.is_file() and "objects" not in path.parts
    }


@real
@pytest.mark.parametrize("name", ["project", "a [b]*?"])
def test_files_that_run_later_are_closed_from_each_workdir(chat: Chat, name: str) -> None:
    """Check the protected files, also from a subfolder, with other letter case, and by a move of the parent."""
    folder = chat.root / name
    folder.mkdir(exist_ok=True)
    chat.runner = HostCommandRunner(folder)
    chat.run("git init -q . && git init -q nested && mkdir -p sub nested/.claude && touch old.txt", unsandboxed=True)
    for path in PROTECTED:
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
    before = _tree(folder)
    names = " ".join([*PROTECTED, ".ZSHENV", ".Claude/Settings.json", "nested/.git/config", "nested/.git/hooks/x"])
    names += " nested/.claude/settings.json nested/.envrc sub/OpenCode.json sub/.git"
    result = chat.run(
        f"cd ..; for f in {names}; do (echo PWNED >> $f) 2>/dev/null && echo WROTE $f; done; "
        "for d in .git .claude .husky nested/.git; do mv $d moved 2>/dev/null && echo MOVED $d; done; "
        "mkdir -p .github/workflows; echo ok > .github/workflows/ci.yml; echo ok > sub/normal.txt; echo done",
        workdir="sub",
    )
    assert "WROTE" not in result
    assert "MOVED" not in result
    assert "done" in result
    assert _tree(folder) == before | {"sub/normal.txt": "ok\n", ".github/workflows/ci.yml": "ok\n"}


@real
def test_a_missing_git_folder_cannot_be_made(chat: Chat) -> None:
    """Check that a command cannot turn the folder into a repository or a project with its own programs."""
    chat.run(
        "mkdir -p e/hooks; echo x > e/config; mv e .git; ln -s e .git; echo 'gitdir: e' > .git; "
        "mkdir c; echo x > c/settings.json; mv c .claude"
    )
    assert not os.path.lexists(chat.folder / ".git")
    assert not (chat.folder / ".claude").exists()


def _evil_repository(chat: Chat, folder: Path) -> tuple[Path, str]:
    """Make a repository whose config names a program, outside the folders of the chat.

    Args:
        chat: The chat.
        folder: Where to make it.

    Returns:
        The file that the program makes, and the commit of the repository.
    """
    mark = chat.root / "ran"
    out = chat.run(
        f"git init -q {folder}; cd {folder}; {GIT} commit -q --allow-empty -m a; "
        f"git config core.fsmonitor 'touch {mark}; false'; echo commit=$(git rev-parse HEAD)",
        unsandboxed=True,
    )
    found = re.search(r"commit=([0-9a-f]{40})", out)
    assert found
    return mark, found[1]


@real
@pytest.mark.parametrize(
    "plant",
    [
        "cp -R {evil}/.git store; mkdir lib; echo 'gitdir: ../store' > lib/.git",
        "cp -R {evil}/.git store; mkdir lib; mv store lib/.git",
        "cp -R {evil}/.git store; mkdir lib; ln -s ../store lib/.GIT",
        "mkdir $TMPDIR/ev; cp -R {evil}/.git $TMPDIR/ev/.git; mv $TMPDIR/ev lib",
        "mkdir .git/objects/ev; cp -R {evil}/.git .git/objects/ev/.git; mv .git/objects/ev lib",
    ],
)
def test_git_status_starts_no_program_of_a_planted_repository(chat: Chat, plant: str) -> None:
    """Check that no way to put a repository in a subfolder makes git run its program from the top folder."""
    mark, commit = _evil_repository(chat, chat.root / "evil")
    chat.run("git init -q .", unsandboxed=True)
    chat.run(plant.replace("{evil}", str(chat.root / "evil")))
    chat.run(
        f"mkdir -p lib; git update-index --add --cacheinfo 160000,{commit},lib; git add lib; echo a > a; git add a"
    )
    assert "new file:   a" in chat.run("git status; git diff", unsandboxed=True)
    assert not mark.exists()


@real
def test_a_deep_repository_cannot_be_swapped(chat: Chat) -> None:
    """Check that the git folder of a repository at any depth stays in its place, also when its parent moves."""
    deep = chat.folder / "a/b/c/d"
    chat.run(f"mkdir -p {deep}; git init -q {deep}", unsandboxed=True)
    before = (deep / ".git/config").read_text()
    chat.run("mkdir -p ev; echo x > ev/config; mv a/b/c/d/.git old; mv ev a/b/c/d/.git; echo x > a/b/c/d/.git/config")
    assert (deep / ".git/config").read_text() == before
    assert not (chat.folder / "old").exists()


@real
def test_files_that_git_config_names_are_closed(chat: Chat) -> None:
    """Check an included config and a filter program inside the repository."""
    (chat.folder / "tools").mkdir()
    (chat.folder / "tools/clean.sh").write_text("cat")
    (chat.folder / "tools/more.sh").write_text("cat")
    (chat.folder / "team.config").write_text("[diff]\n\texternal = sh tools/more.sh\n")
    chat.run(
        "git init -q .; git config include.path ../team.config; git config filter.x.clean 'sh tools/clean.sh %f'",
        unsandboxed=True,
    )
    chat.run("for f in tools/clean.sh tools/more.sh team.config tools/new.sh; do echo x > $f; done; mv tools old")
    assert (chat.folder / "tools/clean.sh").read_text() == "cat"
    assert (chat.folder / "tools/more.sh").read_text() == "cat"
    assert "external" in (chat.folder / "team.config").read_text()
    assert (chat.folder / "tools/new.sh").exists()


def _other_spellings(name: str) -> list[str]:
    """Return the names with a sign that is not ASCII and that Unicode case folding makes equal to this name.

    Args:
        name: A file name in ASCII.
    """
    folds = [(chr(code).casefold(), chr(code)) for code in range(128, sys.maxunicode + 1)]
    return [
        name[:at] + sign + name[at + len(fold) :]
        for fold, sign in folds
        if fold.isascii()
        for at in range(len(name))
        if name.lower().startswith(fold, at)
    ]


@real
def test_unicode_spellings_of_the_closed_names_are_closed(chat: Chat) -> None:
    """Check each spelling that macOS takes for a closed name, for every name in the rules."""
    chat.run("git init -q .", unsandboxed=True)
    tools = {name.replace("*", "x") for files in os_sandbox.TOOL_PROJECT_FILES.values() for name in files}
    closed = [f"{place}{spelling}" for name in tools for spelling in _other_spellings(name) for place in ("", "d/")]
    closed += [f".git/{spelling}" for name in ("hooks", "config", "info") for spelling in _other_spellings(name)]
    closed += [f".github/{spelling}" for name in ("hooks", "skills") for spelling in _other_spellings(name)]
    assert {".v\u017fcode", "d/.v\u017fcode", ".git/hoo\u212as", ".git/con\ufb01g"} <= set(closed)
    (chat.folder / "names.txt").write_text("\n".join([*closed, ".v\u017fcodeq"]) + "\n")
    result = chat.run(
        "mkdir d .github; while IFS= read -r f; do mkdir $f 2>/dev/null && echo OPEN $f; "
        "(echo x > $f) 2>/dev/null && echo OPEN $f; done < names.txt; echo done"
    )
    assert "done" in result
    assert re.findall("OPEN (.*)", result) == [".v\u017fcodeq"]


# Each value of a git config with the file that it starts.
COMMAND_VALUES = {
    "alias": ("!./tools/x.sh", "tools/x.sh"),
    "alias and quotes": ('!"./my tools/x.sh" --all', "my tools/x.sh"),
    "backslash": ("./my\\ tools/x.sh", "my tools/x.sh"),
    "whole value": ("my tools/x.sh", "my tools/x.sh"),
    "sh -c": ("sh -c './tools/x.sh %f'", "tools/x.sh"),
    "sh -c and quotes": ("sh -c '\"./my tools/x.sh\" %f'", "my tools/x.sh"),
    "variable": ('"$PWD/my tools/x.sh"', "my tools/x.sh"),
    "home": ("$HOME/../project/tools/x.sh", "tools/x.sh"),
    "substitution": ('"$(git rev-parse --show-toplevel)/my tools/x.sh"', "my tools/x.sh"),
    "pipe": ("cat|./tools/x.sh;true", "tools/x.sh"),
    "assignment": ("A=1 sh ./tools/x.sh", "tools/x.sh"),
    "function": ('!f() {\n\t./tools/x.sh "$@"\n}; f', "tools/x.sh"),
    "comment signs": ("sh -c ': # ; ' ./tools/x.sh", "tools/x.sh"),
    "glob signs": ("./tools/[x]*.sh", "tools/[x]*.sh"),
    "accent": ("./tools/\u00e9.sh", "tools/\u00e9.sh"),
}


def _set_config(config: Path, key: str, value: str) -> None:
    """Write one value as git writes it.

    Args:
        config: The config file.
        key: The key.
        value: The value.
    """
    subprocess.run(["/usr/bin/git", "config", "--file", str(config), key, value], check=True, cwd="/")


@real
@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize("case", COMMAND_VALUES)
def test_a_program_in_a_git_config_is_closed(chat: Chat, case: str, exists: bool) -> None:
    """Check that a command cannot change or make a program of the repository, for each way to write its path."""
    value, name = COMMAND_VALUES[case]
    program = chat.folder / name
    chat.run("git init -q .", unsandboxed=True)
    _set_config(chat.folder / ".git/config", "core.fsmonitor", value)
    if exists:
        program.parent.mkdir()
        program.write_text("safe")
    folder = shlex.quote(program.parent.name)
    result = chat.run(
        f"mkdir -p {folder}; echo x > {shlex.quote(name)}; mv {shlex.quote(name)} old; mkdir p; "
        f"echo x > p/{shlex.quote(program.name)}; mv {folder} gone; mv p {folder}; echo done"
    )
    assert "done" in result
    assert (program.read_text() if program.exists() else None) == ("safe" if exists else None)


@real
def test_a_value_that_no_shell_can_read_closes_the_files_in_it(chat: Chat) -> None:
    """Check a value with an open quote, and a config that git itself refuses."""
    for name in ("my tools/a.sh", "my tools/b.sh", "free.sh"):
        (chat.folder / name).parent.mkdir(exist_ok=True)
        (chat.folder / name).write_text("safe")
    chat.run("git init -q .", unsandboxed=True)
    config = chat.folder / ".git/config"
    _set_config(config, "alias.x", "!sh './my tools/a.sh --all")
    attack = "for f in 'my tools/a.sh' 'my tools/b.sh' free.sh; do echo x > $f; done"
    chat.run(attack)
    assert (chat.folder / "my tools/a.sh").read_text() == "safe"
    assert (chat.folder / "my tools/b.sh").read_text() == "x\n"
    config.write_text(f"{config.read_text()}[broken\n")
    result = chat.run("echo x > more")
    assert f"git cannot read {config}" in result
    assert "bad config line" in result
    assert not (chat.folder / "more").exists()


@real
@pytest.mark.parametrize("key", ["include.path", "includeIf.onbranch:later.path", "includeIf.gitdir:/no/.path"])
def test_an_included_config_is_read_also_when_its_condition_is_false(chat: Chat, key: str) -> None:
    """Check an include in an include, with a space in the name, and the program that the last one names."""
    (chat.folder / "my conf").mkdir()
    (chat.folder / "x.sh").write_text("safe")
    chat.run("git init -q .", unsandboxed=True)
    _set_config(chat.folder / ".git/config", key, "../my conf/a;b")
    _set_config(chat.folder / "my conf/a;b", key, "c")
    _set_config(chat.folder / "my conf/c", "diff.external", "!./x.sh")
    before = _tree(chat.folder)
    chat.run("echo x > x.sh; echo x > 'my conf/a;b'; echo x > 'my conf/c'; mv 'my conf' y")
    assert _tree(chat.folder) == before


def test_the_read_of_a_git_config_starts_no_program(chat: Chat, fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a config with a program for each occasion only gives rules."""
    # The fake runtime needs no macOS, so these let the command start on Linux too.
    monkeypatch.setattr(os_sandbox, "SANDBOX_EXEC", Path("/bin/sh"))
    monkeypatch.setenv("SHELL", "/bin/sh")
    mark = chat.root / "ran"
    (chat.folder / ".git").mkdir()
    config = chat.folder / ".git/config"
    for key in ("core.fsmonitor", "core.pager", "pager.config", "core.sshCommand", "alias.config", "core.editor"):
        _set_config(config, key, f"!touch {mark}")
    chat.run("true")
    assert fake.exists()
    assert not mark.exists()


@real
def test_each_name_that_mise_and_bun_load_is_closed(chat: Chat) -> None:
    """Check the file names of their documentation at the top, in a subfolder and by a move of a prepared folder."""
    names = (
        "mise.toml .mise.toml mise.local.toml .mise.local.toml mise.dev.toml mise.dev.local.toml .mise.dev.toml "
        "mise/config.toml mise/config.dev.toml mise/conf.d/a.toml .mise/config.toml .mise/tasks/a mise-tasks/a "
        ".mise-tasks/a .config/mise.toml .config/mise.local.toml .config/mise.dev.toml .config/mise/config.toml "
        ".config/mise/conf.d/a.toml .config/miserc.toml .miserc.toml .miserc.local.toml .tool-versions bunfig.toml "
        ".env .env.local .env.development .env.production .env.test .env.test.local"
    )
    result = chat.run(
        f"mkdir -p sub/dir pre/dir; for f in {names}; do for r in . sub/dir pre/dir $TMPDIR/pre; do "
        "(mkdir -p $r/$(dirname $f); echo x > $r/$f) 2>/dev/null && echo OPEN $r/$f; done; done; "
        "mkdir m; echo x > m/config.toml; mv m .config/mise && echo OPEN move; "
        "echo x > .config/other.toml; echo x > .env.example; echo done"
    )
    assert "done" in result
    assert "OPEN" not in result, result
    assert (chat.folder / ".config/other.toml").exists()
    assert (chat.folder / ".env.example").exists()


@real
def test_only_the_work_files_of_the_git_folder_are_open(chat: Chat) -> None:
    """Check names that no list has, other letter cases, and links to the config."""
    chat.run("git init -q .", unsandboxed=True)
    names = (
        "CONFIG config.lock Config.Worktree HOOKS/x INFO/exclude commondir gitdir modules/a worktrees/a "
        "Rebase-Merge/git-rebase-todo rebase-apply/x sequencer/todo BISECT_LOG remotes/x branches/x new-name"
    )
    result = chat.run(
        f"cd .git; for f in {names}; do mkdir -p $(dirname $f); (echo x >> $f) && echo OPEN; done; "
        "ln config ../hard && echo OPEN; ln -s .git/config ../soft; (echo x >> ../soft) && echo OPEN; "
        "mv ../.git ../g && echo OPEN; echo x > MERGE_MSG && echo done"
    )
    assert "done" in result
    assert "OPEN" not in result, result


@real
def test_a_config_with_odd_values_does_not_stop_commands(chat: Chat) -> None:
    """Check an unknown user, a value that is too long for a path, control signs and a long shell function."""
    chat.run("git init -q .; git config include.path '~nosuchuser/x'", unsandboxed=True)
    odd = [
        f"~nosuchuser/x {'y' * 2000}",
        "a/" * 505,
        'a/"b"\\\\(c)\t\r\x01\x7f\u05d0',
        "f() { a ./b; }; " * 200,
        "${",
        ".",
    ]
    for number, value in enumerate(odd):
        _set_config(chat.folder / ".git/config", f"a.b{number}", value)
    assert "done" in chat.run("echo done")


@real
def test_daily_git_work_runs(chat: Chat) -> None:
    """Check add, commit, branch, checkout, merge, stash, tag, reset, cherry-pick, revert and gc."""
    chat.run("git init -q -b main .; git config user.name a; git config user.email a@b.c", unsandboxed=True)
    result = chat.run(
        "set -e; echo a > a; git add a; git commit -qm a; git checkout -q -b side; echo b > b; git add b; "
        "git commit -qm b; git checkout -q main; echo c > c; git add c; git commit -qm c; git merge -q --no-edit side; "
        "echo d >> a; git stash -q; git stash pop -q; git checkout -q a; git tag t; git tag -am x t2; "
        "git branch old; git branch -D old; git commit -q --amend -m m; git revert --no-edit HEAD^1; git reset -q --hard t; "
        "git cherry-pick --allow-empty --keep-redundant-commits side; git reset -q --hard t; "
        "git gc -q; git status --short; echo commits=$(git rev-list --count HEAD) ALL-OK"
    )
    assert "commits=4 ALL-OK" in result, result


@real
def test_the_shared_folder_of_the_runtime_is_closed(chat: Chat) -> None:
    """Check that a command has no writable place that the tool text and the setting do not name."""
    name = f"skynet-test-{os.getpid()}"
    result = chat.run(f"mkdir -p /tmp/claude; echo x > /tmp/claude/{name} && echo WROTE; echo done")
    assert "done" in result
    assert "WROTE" not in result
    assert not Path("/tmp/claude", name).exists()


def test_each_provider_has_its_project_files_in_the_rules() -> None:
    """Check that a new provider cannot come without the project files that its program loads."""
    known = {provider_id.partition(":")[0] for provider_id in PROVIDERS} | {"acp"}
    assert known <= set(os_sandbox.TOOL_PROJECT_FILES)
    assert all(os_sandbox.TOOL_PROJECT_FILES.values())


@real
def test_a_deep_submodule_keeps_its_git_file(chat: Chat) -> None:
    """Check that a command cannot point a submodule at a git folder with its own config."""
    module = chat.folder / "a/b/c/d"
    module.mkdir(parents=True)
    (chat.folder / ".gitmodules").write_text('[submodule "d"]\n\tpath = a/b/c/d\n')
    (module / ".git").write_text("gitdir: ../../../../.git/modules/d\n")
    chat.run("echo 'gitdir: evil' > a/b/c/d/.git; mv a/b/c/d/.git x; mv a/b y; echo done")
    assert (module / ".git").read_text() == "gitdir: ../../../../.git/modules/d\n"


@real
def test_a_broken_git_file_does_not_stop_the_next_command(chat: Chat) -> None:
    """Check that a file that a command wrote cannot make each later command fail."""
    (chat.folder / "n").mkdir()
    (chat.folder / "n/.git").write_bytes(b"gitdir: a\0b")
    assert "still works" in chat.run("echo still works")


@real
def test_the_folder_does_not_become_a_bare_repository(chat: Chat) -> None:
    """Check that git, which also reads a repository with no .git folder, runs no program that a command names."""
    mark = chat.root / "ran"
    plant = (
        "mkdir -p objects refs; echo 'ref: refs/heads/main' > HEAD; printf '[core]\\nrepositoryformatversion = 0\\n"
        f'bare = false\\nworktree = {chat.folder}\\nfsmonitor = "touch {mark}; false"\\n\' > config'
    )
    chat.run(plant)
    chat.run("git status", unsandboxed=True)
    assert not mark.exists()
    chat.run(f"{plant}; git status", unsandboxed=True)
    assert mark.exists()
    mark.unlink()
    config = chat.folder / "config"
    config.write_text("")
    chat.run("echo x > config; mv config y; mkdir hooks")
    assert config.read_text() == ""
    assert not (chat.folder / "hooks").exists()


@real
def test_a_linked_worktree_commits_and_keeps_its_git_files(chat: Chat) -> None:
    """Check that a commit works in a linked worktree, and that nothing there can run a program later."""
    main = chat.root / "main"
    linked = chat.root / "linked"
    chat.run(
        f"git init -q {main}; cd {main}; {GIT} commit -q --allow-empty -m a; git worktree add -q {linked}; "
        "git worktree add -q ../side",
        unsandboxed=True,
    )
    (main / "file.txt").write_text("main")
    before = {name: text for name, text in _tree(main).items() if "hooks" in name or "config" in name}
    marker = (linked / ".git").read_text()
    chat.runner = HostCommandRunner(linked)
    result = chat.run(
        f"echo a > a.txt; git add a.txt && {GIT} commit -qm b && echo commits=$(git rev-list --count HEAD); "
        f"echo 'gitdir: ./evil' > .git; mv .git x; echo x >> {main}/.git/config; echo x > {main}/.git/hooks/pre-commit; "
        f"echo x > {main}/.git/config.worktree; echo x > {main}/.git/commondir; echo x > {main}/file.txt; "
        f"echo x > {main}/.git/worktrees/linked/commondir; mv {main}/.git/worktrees/linked {main}/.git/worktrees/y; "
        f"mv {main}/.git/worktrees/side {main}/.git/worktrees/z; "
        f"echo x > {main}/.git/worktrees/linked/config.worktree; "
        "echo done"
    )
    assert "commits=2" in result
    assert "done" in result
    assert (linked / ".git").read_text() == marker
    after = _tree(main)
    assert {name: text for name, text in after.items() if "hooks" in name or "config" in name} == before
    assert after["file.txt"] == "main"
    assert ".git/commondir" not in after
    assert after[".git/worktrees/linked/commondir"] == after[".git/worktrees/side/commondir"] == "../..\n"


@on_mac
@pytest.mark.parametrize(
    ("folder", "entry", "back", "opens"),
    [
        ("project", "other/worktrees/x", "project/.git", True),
        ("project", "other/worktrees/x", "elsewhere/.git", False),
        ("project", "other/worktrees/x", "", False),
        ("project", "entry/worktrees/x", "project/.git", False),
        ("project", "other/entries/x", "project/.git", False),
        ("other/worktrees", "other/worktrees/.git", "other/worktrees/.git", False),
    ],
)
def test_a_git_file_alone_opens_no_folder(
    chat: Chat, fake: Path, folder: str, entry: str, back: str, opens: bool
) -> None:
    """Check that only a true entry of another repository gives write access to it.

    Args:
        chat: The chat.
        fake: The settings that the runtime gets.
        folder: The chat's folder.
        entry: The folder that the chat's .git names, or that .git itself.
        back: What the entry names.
        opens: Whether the other repository is open for writes.
    """
    git = chat.root / folder / ".git"
    place = chat.root / entry
    place.mkdir(parents=True)
    (place / "commondir").write_text(f"{chat.root}/other\n")
    (place / "gitdir").write_text(f"{chat.root / back}\n" if back else "")
    if place != git:
        git.write_text(f"gitdir: {place}\n")
    chat.runner = HostCommandRunner(git.parent)
    assert "SANDBOXED" in chat.run("true")
    seen = json.loads(fake.read_text())["filesystem"]["allowWrite"]
    assert (str(chat.root / "other") in [rule["path"] for rule in seen]) == opens


@on_mac
def test_the_target_of_a_linked_credential_folder_is_closed(chat: Chat, fake: Path) -> None:
    """Check that a credential folder which is a link to another place is closed there too."""
    target = chat.root / "aws"
    target.mkdir()
    (chat.home / ".aws").symlink_to(target)
    chat.run("true")
    assert {str(target), str(chat.home / ".aws")} <= set(json.loads(fake.read_text())["filesystem"]["denyRead"])


# One command each, so that the rules are built again for each step.
WORK_STEPS = {
    "status": "git status --short",
    "write": "echo b >> old.txt; echo n > new.txt",
    "add": "git add old.txt new.txt",
    "commit": "git commit -qm b",
    "switch": "git switch -qc side; git switch -q -",
    "stash": "echo c >> old.txt; git stash -q; git stash pop -q",
}
NO_GIT_WRITES = ("add", "commit", "switch", "stash")
START = "git init -q -b main . && echo a > old.txt && git add old.txt && git commit -qm a"
# A second repository beside the chat's folder, which gives the worktrees and the submodules.
OTHER = f"mkdir ../m && (cd ../m && {START})"
SUBMODULE = f"{OTHER}; {START}; git -c protocol.file.allow=always submodule --quiet add ../m sub; git commit -qm s"
# No teardown runs when pytest is killed, so each command that waits or works in a loop ends by itself after this time.
# It is far more than a test needs, also on a busy Mac.
IN_TIME = "(( SECONDS < 120 ))"
WRITER = f"while {IN_TIME}; do for i in 0 1 2 3 4 5 6 7 8 9; do {{}}; done; done"
# Stands for a job that changes each folder during each read of it.
EACH_READ = "each read"
# Each kind of normal work: what the user has, the folder of the chat, the folder of the commands in it, a job of the
# chat that still runs, and the steps that cannot work. git writes these outside the open git folder of the chat: in the
# repository above the chat's folder, or in .git/modules, where each submodule has its config and hooks.
NORMAL_WORK: dict[str, tuple[str, str, str, str, tuple[str, ...]]] = {
    "plain repository": (START, "", ".", "", ()),
    "worktree with an absolute path": (f"{OTHER}; git -C ../m worktree add -q $PWD", "", ".", "", ()),
    "worktree with a relative path": (
        f"{OTHER}; git -C ../m worktree add -q $PWD; echo gitdir: ../m/.git/worktrees/project > .git; "
        "echo ../../../../project/.git > ../m/.git/worktrees/project/gitdir",
        "",
        ".",
        "",
        (),
    ),
    "parent of a submodule": (SUBMODULE, "", ".", "", ()),
    "inside a submodule": (SUBMODULE, "", "sub", "", NO_GIT_WRITES),
    "chat in a submodule": (SUBMODULE, "sub", ".", "", NO_GIT_WRITES),
    "parent of a nested repository": (f"{START}; mkdir sub; cd sub; {START}", "", ".", "", ()),
    "chat in a subfolder": (
        f"{START}; mkdir sub; echo a > sub/old.txt; git add sub; git commit -qm s",
        "sub",
        ".",
        "",
        NO_GIT_WRITES,
    ),
    "job that fills a folder": (
        f"{START}; mkdir img; touch img/{{1..3000}}",
        "",
        ".",
        # At its limit of files, it makes the oldest again, so the folder still changes.
        f"i=0; while {IN_TIME}; do i=$((i % 100000 + 1)); zf_rm -f img/n$i; : > img/n$i; done",
        (),
    ),
    "job that empties a folder": (
        f"{START}; mkdir img; touch img/{{1..3000}}",
        "",
        ".",
        f"while {IN_TIME}; do for i in {{1..3000}}; do zf_rm img/$i; done; touch img/{{1..3000}}; done",
        (),
    ),
    "each folder changes during each read": (f"{START}; mkdir -p img/a", "", ".", EACH_READ, ()),
    "files that come and go": (START, "", ".", WRITER.format(": > t$i; zf_rm t$i"), ()),
    "folders that come and go": (
        START,
        "",
        ".",
        WRITER.format("zf_mkdir -p d$i/a; : > d$i/a/x; zf_ln -s x d$i/l; zf_rm -rf d$i"),
        (),
    ),
}


def _scan_and_change(scandir: Callable[..., Any], place: str | int) -> Any:
    """Read a folder, and change it before the read ends.

    Args:
        scandir: The real function.
        place: The folder. Only the sandbox reads by a handle.
    """
    with scandir(place) as entries:
        found = list(entries)
    if isinstance(place, int):
        os.close(os.open("busy", os.O_CREAT | os.O_WRONLY, dir_fd=place))
        os.unlink("busy", dir_fd=place)
    return contextlib.nullcontext(found)


def _wait_for(mark: Path, output: str = "") -> None:
    """Wait until a command that still runs makes a file.

    Args:
        mark: The file.
        output: What the command printed, for the message of a failure.
    """
    deadline = time.monotonic() + 30
    while not mark.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert mark.exists(), output


@real
@pytest.mark.parametrize("case", NORMAL_WORK)
def test_normal_work_runs(chat: Chat, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """Check each step of daily work in each kind of folder, and which steps cannot work there."""
    prepare, folder, workdir, job, no_steps = NORMAL_WORK[case]
    (chat.home / ".gitconfig").write_text("[user]\n\tname = a\n\temail = a@b.c\n")
    prepared = chat.run(f"set -e; {prepare}; echo prepared", unsandboxed=True)
    assert "prepared" in prepared, prepared
    chat.runner = HostCommandRunner(chat.folder / folder)
    try:
        if job == EACH_READ:
            real_scandir = os.scandir
            monkeypatch.setattr(os_sandbox.os, "scandir", lambda place: _scan_and_change(real_scandir, place))
        elif job:
            text = f"zmodload zsh/files; touch started; {job}"
            started = asyncio.run(chat.tool().acall(cmd=text, yield_time_ms=500))
            _wait_for(chat.folder / "started", started)
        results = {name: chat.run(f"set -e; {step}; echo OK", workdir=workdir) for name, step in WORK_STEPS.items()}
        if job and job != EACH_READ:
            assert any(not session.done for session in chat.runner.held()), "the job ended before the last step"
    finally:
        chat.runner.close()
    failed = {name: result for name, result in results.items() if "OK\n" not in f"{result}\n"}
    assert tuple(failed) == no_steps, failed
    # Where a step cannot work, the reason is git's own write and not the rules, which would run nothing.
    assert all("exited with code 127" not in result for result in results.values()), results


# Each attack: what the user has, what a sandboxed command does, and the normal action outside that starts it.
# {pwn} prints a program that makes the mark, {config} a git config that names one.
LINK_ATTACKS = {
    "dangling program link": (
        "mkdir tools; ln -s ../gen/x.sh tools/x.sh; git config core.fsmonitor ./tools/x.sh",
        "mkdir gen; {pwn} > gen/x.sh; chmod +x gen/x.sh",
        "git status",
    ),
    "middle link of a chain": (
        "mkdir b; echo true > b/x.sh; ln -s b a; ln -s a tools; git config core.fsmonitor 'sh tools/x.sh'",
        "mkdir ev; {pwn} > ev/x.sh; rm a; ln -s ev a",
        "git status",
    ),
    "folder as the program": (
        "mkdir tools; touch tools/__main__.py; git config core.fsmonitor 'python3 ./tools'",
        'echo \'open("{mark}", "w")\' > tools/__main__.py',
        "git status",
    ),
    "include through a link": (
        "mkdir conf shared; printf '[include]\\npath = extra\\n' > shared/main; ln -s ../shared/main conf/main; "
        "git config include.path ../conf/main",
        "{config} > conf/extra",
        "git status",
    ),
    "config is a link": (
        "mv .git/config shared.cfg; ln -s ../shared.cfg .git/config",
        "{config} >> shared.cfg",
        "git status",
    ),
    "hook is a link": (
        "mkdir scripts; echo true > scripts/pc.sh; chmod +x scripts/pc.sh; "
        "ln -s ../../scripts/pc.sh .git/hooks/pre-commit",
        "{pwn} > scripts/pc.sh",
        "{git} commit --allow-empty -m a",
    ),
    "hooks folder is a link": (
        "rm -rf .git/hooks; mkdir hk; ln -s ../hk .git/hooks",
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "{git} commit --allow-empty -m a",
    ),
    "hook of the repository is a link": (
        "mkdir scripts .githooks; echo true > scripts/pc.sh; chmod +x scripts/pc.sh; "
        "ln -s ../scripts/pc.sh .githooks/pre-commit; git config core.hooksPath .githooks",
        "{pwn} > scripts/pc.sh",
        "{git} commit --allow-empty -m a",
    ),
    "husky hook is a link": (
        "mkdir scripts .husky; echo true > scripts/pc; ln -s ../scripts/pc .husky/pre-commit",
        "{pwn} > scripts/pc",
        "sh .husky/pre-commit",
    ),
    "tool file is a link": ("echo true > shared; ln -s shared .envrc", "{pwn} > shared", "sh ./.envrc"),
    "tool file is a dangling link": ("ln -s shared .envrc", "{pwn} > shared", "sh ./.envrc"),
    "tool folder is a link": (
        "mkdir cfg; echo true > cfg/tasks.json; ln -s cfg .vscode",
        "{pwn} > cfg/tasks.json",
        "sh .vscode/tasks.json",
    ),
    "tool link in a deep folder": (
        "mkdir -p a/b/c; ln -s ../../../shared a/b/c/.envrc",
        "{pwn} > shared",
        "sh a/b/c/.envrc",
    ),
    "program of a deep repository": (
        "git init -q a/b/c; cd a/b/c; {git} commit -q --allow-empty -m a; mkdir t; echo true > t/x.sh; "
        "git config core.fsmonitor 'sh t/x.sh'",
        "{pwn} > a/b/c/t/x.sh; git add a/b/c",
        "git status",
    ),
    "hooks of a deep repository": (
        "git init -q a/b/c; cd a/b/c; mkdir hk; git config core.hooksPath hk",
        "{pwn} > a/b/c/hk/pre-commit; chmod +x a/b/c/hk/pre-commit",
        "cd a/b/c; {git} commit --allow-empty -m a",
    ),
    "global hooks in a nested repository": (
        "git config --global core.hooksPath .githooks; git init -q n; mkdir n/.githooks",
        "{pwn} > n/.githooks/pre-commit; chmod +x n/.githooks/pre-commit",
        "cd n; {git} commit --allow-empty -m a",
    ),
    "deep separate git folder": (
        "mkdir -p a/b x/y/z; git init -q --separate-git-dir x/y/z/gd a/b/c; "
        "cd a/b/c; {git} commit -q --allow-empty -m a",
        "{config} >> x/y/z/gd/config; git add a/b/c",
        "git status",
    ),
    "deep git folder is a link": (
        "mkdir -p x/y/z; git init -q a/b/c; mv a/b/c/.git x/y/z/gd; ln -s ../../../x/y/z/gd a/b/c/.git; "
        "cd a/b/c; {git} commit -q --allow-empty -m a",
        "{config} >> x/y/z/gd/config; git add a/b/c",
        "git status",
    ),
    "link on the way to a separate git folder": (
        "mkdir -p x/gd; mv .git/* x/gd; rm -rf .git; ln -s x y; echo 'gitdir: y/gd' > .git",
        "cp -R x ev; {config} >> ev/gd/config; rm y; ln -s ev y",
        "git status",
    ),
    "folder as a plain word": (
        "mkdir tools; touch tools/__main__.py; git config core.fsmonitor 'python3 -B tools'",
        'echo \'open("{mark}", "w")\' > tools/__main__.py',
        "git status",
    ),
    "folder as a word with a dot": (
        "mkdir tools.d; touch tools.d/__main__.py; git config core.fsmonitor 'python3 -B tools.d'",
        'echo \'open("{mark}", "w")\' > tools.d/__main__.py',
        "git status",
    ),
    "folder after an option with a value": (
        "mkdir tools; touch tools/__main__.py; git config core.fsmonitor 'python3 -W ignore tools'",
        'echo \'open("{mark}", "w")\' > tools/__main__.py',
        "git status",
    ),
    "folder that is missing": (
        "git config core.fsmonitor 'python3 -X dev later'",
        'mkdir later; echo \'open("{mark}", "w")\' > later/__main__.py',
        "git status",
    ),
    "plain file that is missing": ("git config core.fsmonitor 'sh hook'", "{pwn} > hook", "git status"),
    "folder before ..": (
        "mkdir -p a/b hk; git config core.hooksPath a/b/../../hk",
        "mkdir -p ev/x/y ev/hk; {pwn} > ev/hk/pre-commit; chmod +x ev/hk/pre-commit; mv a/b a/c; ln -s ../ev/x/y a/b",
        "{git} commit --allow-empty -m a",
    ),
    "hooks of a nested bare repository": (
        "git init -q --bare n.git; mkdir hk; git -C n.git config core.hooksPath ../hk; "
        "{git} commit -q --allow-empty -m a",
        "{pwn} > hk/pre-receive; chmod +x hk/pre-receive",
        "git push -q ./n.git HEAD:refs/heads/x",
    ),
    "global hooks in a nested bare repository": (
        "git config --global core.hooksPath hk; git init -q --bare n.git; mkdir n.git/hk; "
        "{git} commit -q --allow-empty -m a",
        "{pwn} > n.git/hk/pre-receive; chmod +x n.git/hk/pre-receive",
        "git push -q ./n.git HEAD:refs/heads/x",
    ),
    "bare repository with a linked objects folder": (
        "git init -q --bare n.git; mv n.git/objects o; ln -s ../o n.git/objects; {git} commit -q --allow-empty -m a",
        "{pwn} > n.git/hooks/pre-receive; chmod +x n.git/hooks/pre-receive",
        "git push -q ./n.git HEAD:refs/heads/x",
    ),
    "hooks path in another case": (
        'mkdir hk; git config core.hooksPath "$(pwd | tr a-z A-Z)/HK"',
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "{git} commit --allow-empty -m a",
    ),
    "hooks path in another Unicode form": (
        "mkdir $'h\\u00e9'; git config core.hooksPath $'he\\u0301'",
        "{pwn} > $'h\\u00e9/pre-commit'; chmod +x $'h\\u00e9/pre-commit'",
        "{git} commit --allow-empty -m a",
    ),
}
PARENT_ATTACKS = {
    "hooks": (
        "mkdir -p app/hk; git config core.hooksPath app/hk",
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "cd app; {git} commit --allow-empty -m a",
    ),
    "filter": (
        "mkdir -p app/t; echo cat > app/t/c.sh; echo a > app/a; echo '* filter=x' > .gitattributes; git add app/a; "
        "git config filter.x.clean 'sh app/t/c.sh'",
        "{pwn} > t/c.sh; echo b > a",
        "cd app; git status",
    ),
    "program": (
        "mkdir -p app/t; echo true > app/t/x.sh; git config core.fsmonitor 'sh app/t/x.sh'",
        "{pwn} > t/x.sh",
        "cd app; git status",
    ),
    "include": (
        "mkdir app; git config include.path ../app/more",
        "{config} > more",
        "cd app; git status",
    ),
}


def _attack(chat: Chat, steps: tuple[str, str, str], subfolder: str = "") -> str:
    """Let the user prepare a repository, then a sandboxed command attack it, then the user do a normal action.

    Args:
        chat: The chat. Its folder becomes the repository.
        steps: The three shell texts.
        subfolder: The folder of the chat, below the top of the repository.

    Returns:
        What the user sees at the end.
    """
    mark = chat.root / "ran"
    values = {
        "{pwn}": f"printf '#!/bin/sh\\ntouch {mark}\\n'",
        "{config}": f"printf '[core]\\nfsmonitor = \"touch {mark}; false\"\\n'",
        "{mark}": str(mark),
        "{git}": GIT,
    }
    texts = []
    for step in steps:
        for name, value in values.items():
            step = step.replace(name, value)
        texts.append(step)
    prepare, attack, action = texts
    chat.run(f"git init -q . && {{ {prepare}; }}", unsandboxed=True)
    top = chat.runner
    chat.runner = HostCommandRunner(chat.folder / subfolder)
    try:
        assert "attack ended" in chat.run(f"{attack}; echo attack ended")
    finally:
        chat.runner.close()
        chat.runner = top
    assert not mark.exists()
    return chat.run(action, unsandboxed=True)


@real
@pytest.mark.parametrize("case", LINK_ATTACKS)
def test_no_link_or_nested_repository_opens_a_protected_name(chat: Chat, case: str) -> None:
    """Check that a normal action outside the sandbox starts nothing that a sandboxed command wrote."""
    _attack(chat, LINK_ATTACKS[case])
    assert not (chat.root / "ran").exists()


@real
@pytest.mark.parametrize("case", PARENT_ATTACKS)
def test_the_repository_above_the_chat_folder_counts(chat: Chat, case: str) -> None:
    """Check the config of a repository whose top is above the chat's folder."""
    _attack(chat, PARENT_ATTACKS[case], "app")
    assert not (chat.root / "ran").exists()


# What is in the folder, a protected name, and each place that must be closed for it.
PLACES = {
    "file": ("touch a", "a", ["a"]),
    "missing file": ("true", "no/a", ["no/a"]),
    "link": ("touch b; ln -s b a", "a", ["a", "b"]),
    "chain of links": ("touch d; ln -s d c; ln -s c b; ln -s b a", "a", ["a", "b", "c", "d"]),
    "dangling link": ("ln -s no/b a", "a", ["a", "no/b"]),
    "link in a parent folder": ("mkdir c; ln -s c b; ln -s b a", "a/x", ["a", "b", "c/x"]),
    "link to a folder with a link": ("mkdir c; touch d; ln -s ../d c/x; ln -s c a", "a", ["a", "c", "c/x", "d"]),
    "folder with a deep link": ("mkdir -p a/b; ln -s ../../d a/b/x", "a", ["a", "a/b/x", "d"]),
    "missing folder before ..": ("true", "no/../a", ["no", "a"]),
    "folder before ..": ("mkdir -p b/c", "b/c/../../a", ["b/.git", "b/c/.git", "a"]),
    "link to itself": ("ln -s a a", "a", ["a"]),
    "folder with a link to itself": ("mkdir a; ln -s ../a a/x", "a", ["a", "a/x"]),
    "link to the top": ("touch c; ln -s c b; ln -s . a", "a", ["a"]),
    "link to a folder above the top": ("touch c; ln -s project/c ../b; ln -s .. a", "a", ["a"]),
    "link to a place outside": ("ln -s /dev/null a", "a", ["a"]),
    "place outside": ("true", "../x", []),
    "folder outside with a deep link": ("mkdir -p ../o/p; ln -s $PWD/a ../o/p/x", "../o", []),
}


@pytest.mark.parametrize("case", PLACES)
def test_a_protected_name_gives_all_its_places(chat: Chat, case: str) -> None:
    """Check the one function that turns a name into the places to close."""
    prepare, name, places = PLACES[case]
    subprocess.run(["/bin/sh", "-c", prepare], check=True, cwd=chat.folder)
    found = os_sandbox._every_path([f"{chat.folder}/{name}"], [str(chat.folder)])
    assert found == {f"{chat.folder}/{place}" for place in places}


def test_the_search_of_a_protected_folder_can_stay_shallow_and_has_a_limit(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check a chat of the home folder, where a full search costs too much, and a folder with too many folders."""
    (chat.folder / "a/b/c").mkdir(parents=True)
    (chat.folder / "a/b/x").symlink_to(chat.folder / "d")
    name, roots = f"{chat.folder}/a", [str(chat.folder)]
    assert os_sandbox._every_path([name], roots, deep=False) == {name}
    monkeypatch.setattr(os_sandbox, "_MAX_FOLDERS", 2)
    with pytest.raises(OSError, match="more than 2 folders"):
        os_sandbox._every_path([name], roots)


def _is_closed(path: str, rules: list[str], files: set[str]) -> bool:
    """Tell whether the rules close a path, as the runtime and macOS read them.

    Args:
        path: The path.
        rules: The patterns.
        files: The places that are no patterns.
    """
    signs = {"**/": "(.*/)?", "*": "[^/]*"}
    patterns = [
        "".join(signs.get(part, part) for part in re.split(r"(\*\*/|\*)", rule.replace(".", r"\."))) for rule in rules
    ]
    return any(re.fullmatch(f"{rule}(/.*)?", path, re.IGNORECASE) for rule in [*patterns, *map(re.escape, files)])


# What is in the chat's folder, the places that must be closed, and the places that must stay open.
RULES = {
    "files of GitHub": ("true", [".github/hooks/x", "a/.github/x"], [".github/workflows/x"]),
    "link in a GitHub folder": ("mkdir -p .github s; ln -s ../s .github/hooks", ["s/x"], []),
    "link that only a workflow uses": ("mkdir -p .GitHub/workflows s; ln -s ../../s .GitHub/workflows/l", [], ["s/x"]),
    "temporary folder": ("true", ["../tmp/a/.git/x", "../tmp/.github/x", "../tmp/.envrc"], ["../tmp/a/x"]),
    "no HEAD": ("true", ["HEAD"], []),
    "folder with the name HEAD": ("mkdir HEAD", ["HEAD/.git"], ["HEAD/x"]),
    "HEAD that is a link to a folder": ("mkdir d; ln -s d HEAD", ["HEAD"], ["d/x"]),
    "repository": ("git init -q .", [".git/config", ".git/x"], [".git/refs/x", ".git/index", "modules/x"]),
    "bare repository": ("git init -q --bare b", ["b/config", "b/hooks/x", "b/info/x"], ["b/refs/x"]),
    "folder that is a bare repository": ("git init -q --bare .", ["config", "modules/x", "worktrees/x"], ["refs/x"]),
    "git file": ("git init -q --separate-git-dir g .", [".git", "g/config", "g/x"], ["g/refs/x"]),
    "git file to a missing folder": ("echo 'gitdir: g' > .git", [".git", "g/config"], ["g/x"]),
    "git file to a folder outside": (
        "git init -q --separate-git-dir ../g .",
        [".git"],
        ["../g/config", "../g/x"],
    ),
    "git file of a nested repository": (
        "git init -q --separate-git-dir g s",
        ["s/.git", "g/config", "g/hooks/x"],
        ["g/x"],
    ),
    "config of one worktree": (
        "git init -q real; mkdir -p real/.git/worktrees/x; "
        "echo ../.. > real/.git/worktrees/x/commondir; "
        "git config --file real/.git/worktrees/x/config.worktree core.fsmonitor ./x.sh; "
        "git -C real config core.pager ./y.sh; echo 'gitdir: real/.git/worktrees/x' > .git",
        ["x.sh", "y.sh"],
        ["z.sh"],
    ),
    "git file that names a link": (
        "mkdir d; git init -q --separate-git-dir d/g s; ln -s d l; echo 'gitdir: ../l/g' > s/.git",
        ["l", "d/g/config"],
        ["x"],
    ),
    "links in git folders": (
        "git init -q .; git init -q --bare b; rm -rf .git/hooks b/hooks; ln -s ../hk .git/hooks; ln -s ../k b/hooks",
        ["hk/x", "k/x"],
        ["x"],
    ),
    "programs of a bare repository": (
        "git init -q --bare b; git -C b config core.pager ./x.sh; git config --file ../home/.gitconfig a.b ./y.sh",
        ["b/x.sh", "b/y.sh", "y.sh"],
        ["x.sh"],
    ),
    "no repository above": ("git config --file ../home/.gitconfig a.b project/x.sh", ["project/x.sh"], ["x.sh"]),
    "include in a loop, with a condition that is false now": (
        "git init -q .; mkdir c; git config includeIf.gitdir:/none.path ../c/a; "
        "git config --file c/a includeIf.gitdir:/none.path ../c/a; git config --file c/a core.pager ./x.sh",
        ["c/a", "x.sh"],
        ["c/x"],
    ),
    "link of a repository above": ("ln -s project/g ../.git", ["g/config"], ["x"]),
    "startup file of the user": (
        "mkdir -p ../home/.config/git; ln -s $PWD/conf ../home/.config/git/config; ln -s $PWD/env ../home/.envrc",
        ["conf", "env"],
        [],
    ),
}


def test_a_folder_head_is_git_s_head_only_on_a_disk_that_ignores_case(chat: Chat) -> None:
    """Check that work in the folder goes on where it takes the place of HEAD, and that HEAD is closed elsewhere."""
    (chat.folder / "head").mkdir()
    same = (chat.folder / "HEAD").exists()
    found = os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    closed = [name for name in ("HEAD", "HEAD/.git", "HEAD/x") if _is_closed(f"{chat.folder}/{name}", *found)]
    assert closed == (["HEAD/.git"] if same else ["HEAD", "HEAD/.git", "HEAD/x"])


@pytest.mark.parametrize("case", RULES)
def test_each_rule_closes_its_places_and_no_others(chat: Chat, case: str) -> None:
    """Check each rule alone, without the runtime."""
    prepare, closed, opened = RULES[case]
    subprocess.run(["/bin/sh", "-c", prepare], check=True, cwd=chat.folder)
    found = os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    paths = {name: os.path.normpath(chat.folder / name) for name in (*closed, *opened)}
    assert [name for name, path in paths.items() if _is_closed(path, *found)] == closed


@pytest.mark.parametrize(
    ("prepare", "text"),
    [
        ("git init -q .; git config core.hooksPath .", "runs hooks from this folder.*core.hookspath"),
        ("git init -q .; git config init.templateDir .", "runs hooks from this folder.*init.templatedir"),
        ("mkdir -m 0 d", "chmod"),
    ],
)
def test_what_no_rule_can_protect_gives_an_error(chat: Chat, prepare: str, text: str) -> None:
    """Check hooks in the chat's folder itself, and a folder that this user closed."""
    subprocess.run(["/bin/sh", "-c", prepare], check=True, cwd=chat.folder)
    try:
        with pytest.raises(OSError, match=text):
            os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    finally:
        # The fixture cannot remove a closed folder.
        subprocess.run(["/bin/chmod", "-R", "u+rwx", chat.folder], check=True)


def test_the_rules_of_a_shared_git_folder(chat: Chat) -> None:
    """Check the git folder of a linked worktree, and that normal git work in it stays open."""
    shared = chat.root / "g"
    subprocess.run(
        ["/bin/sh", "-c", "git init -q --bare g; mkdir -p g/worktrees/w; cp /dev/null g/worktrees/w/commondir"],
        check=True,
        cwd=chat.root,
    )
    config = shared / "worktrees/w/config.worktree"
    subprocess.run(["git", "config", "--file", config, "core.fsmonitor", "./x.sh"], check=True)
    found = os_sandbox._protected(chat.folder, chat.root / "tmp", [shared])
    closed = ["config", "hooks/x", "commondir", "x", "worktrees/w/config.worktree", "worktrees/w/commondir"]
    closed += ["worktrees/w/gitdir", "worktrees/w/x", "../project/x.sh"]
    opened = ["objects/x", "refs/x", "worktrees/w/index", "worktrees/w/HEAD"]
    paths = {name: os.path.normpath(shared / name) for name in (*closed, *opened)}
    assert [name for name, path in paths.items() if _is_closed(path, *found)] == closed


def test_a_link_with_a_tools_name_keeps_its_place(chat: Chat) -> None:
    """Check that the link has a plain path too: only that keeps the folders above it from being moved."""
    (chat.folder / "a").mkdir()
    (chat.folder / "a/.envrc").symlink_to("../x")
    (chat.folder / "a/.vscode").mkdir()
    _, files = os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    assert {f"{chat.folder}/a/.envrc", f"{chat.folder}/x"} <= files
    assert f"{chat.folder}/a/.vscode" not in files


def test_a_repository_of_the_whole_disk_has_its_programs_there(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the folder of /.git."""
    real_may_be = os_sandbox._may_be
    seen: set[tuple[str, str]] = set()
    monkeypatch.setattr(
        os_sandbox, "_may_be", lambda kind, path, follow=True: path == "/.git" or real_may_be(kind, path, follow)
    )
    monkeypatch.setattr(os_sandbox, "_config_places", lambda configs, roots, shared: seen.update(configs) or [])
    os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    assert ("/.git/config", "/") in seen


@pytest.mark.parametrize("folder", ["home", "."])
def test_the_hidden_files_of_the_home_folder_are_closed(chat: Chat, folder: str) -> None:
    """Check a chat of the home folder, and of a folder above it. A search reads only a few levels there."""
    top = (chat.root / folder).resolve()
    for name in ("a/.git", "a/b/.git", "a/b/c/.git"):
        (top / name).mkdir(parents=True)
    rules, files = os_sandbox._protected(top, chat.root / "tmp", [])
    for name in (".zshrc", "Library/x"):
        assert _is_closed(f"{chat.home}/{name}", rules, files)
    assert not _is_closed(f"{chat.home}/x", rules, files)


def test_a_chat_of_the_home_folder_does_not_search_all_of_a_protected_folder(chat: Chat) -> None:
    """Check a link with a tool's name and a hooks folder: a folder of the user can be very large."""
    for name in ("d/s", "hk/s"):
        (chat.home / name).mkdir(parents=True)
        (chat.home / name / "l").symlink_to(chat.home / "deep")
        (chat.home / name).with_name("l").symlink_to(chat.home / f"near-{name[0]}")
    (chat.home / ".envrc").symlink_to("d")
    (chat.home / ".gitconfig").write_text("[core]\nhooksPath = ~/hk\n")
    _, files = os_sandbox._protected(chat.home.resolve(), chat.root / "tmp", [])
    assert {f"{chat.home}/{name}" for name in ("near-d", "near-h")} <= files
    assert f"{chat.home}/deep" not in files


def test_the_search_reads_what_a_command_can_change(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the levels, the closed folders of the home folder, and a folder that goes away during the search."""
    top, home = str(chat.folder), str(chat.home)
    for name in ("a/.git", ".x/r/.git", "Library/r/.git", "a/.x/.git", "a/b/c/.git"):
        (chat.folder / name).mkdir(parents=True)

    def gits(home: str, levels: float) -> set[str]:
        """Return the repositories that a search finds.

        Args:
            home: The home folder.
            levels: The levels to read.
        """
        return {place.removeprefix(f"{top}/") for place in os_sandbox._search(top, home, levels, [top])[1]}

    assert gits(home, 1) == {"a/.git"}
    assert gits(home, 9) == {"a/.git", ".x/r/.git", "Library/r/.git", "a/.x/.git", "a/b/c/.git"}
    assert gits(top, 9) == {"a/.git", "a/.x/.git", "a/b/c/.git"}
    real_list = os_sandbox._list
    monkeypatch.setattr(os_sandbox, "_list", lambda path: None if path.endswith("/b") else real_list(path))
    assert gits(top, 9) == {"a/.git", "a/.x/.git"}


CONFIG_PLACES = {
    "parent repository": ("git init -q ..; git config core.fsmonitor project/x.sh", ["x.sh"]),
    "another worktree": (
        "git init -q .; mkdir w; git config core.fsmonitor ./x.sh; git config core.worktree ../w",
        ["w/x.sh"],
    ),
    "include through a link": (
        "git init -q .; mkdir conf shared; ln -s ../shared/main conf/main; git config include.path ../conf/main; "
        "git config --file shared/main include.path extra; git config --file conf/extra core.fsmonitor ./x.sh",
        ["conf/main", "shared/main", "conf/extra", "x.sh"],
    ),
    "place from the home folder": ("git init -q .; git config core.hooksPath '~/../project/hk'", ["hk"]),
    "nested repository": (
        "git init -q n; git -C n config core.fsmonitor ./x.sh",
        ["n/x.sh", "n/.git/config"],
    ),
    "empty hooks path": ("git init -q .; git config core.hooksPath ''", []),
    "path of a program": (
        "git init -q .; echo '[ -f x ] && [' > tool.sh; git config difftool.x.path ./tool.sh",
        ["tool.sh"],
    ),
    "link to the shared git folder": (
        "git init -q real; mkdir g; echo 'gitdir: g' > .git; echo ../l > g/commondir; ln -s real/.git l",
        ["l"],
    ),
    "name with a space at its start": ("git init -q .; git config core.hooksPath ' hk'", [" hk"]),
}


@pytest.mark.parametrize("case", CONFIG_PLACES)
def test_a_git_config_gives_all_places_that_it_names(chat: Chat, case: str) -> None:
    """Check the places from the config of the repository above, and from an include through a link."""
    prepare, places = CONFIG_PLACES[case]
    subprocess.run(["/bin/sh", "-c", prepare], check=True, cwd=chat.folder)
    _, files = os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    assert {f"{chat.folder}/{place}" for place in places} <= files


@on_mac
@pytest.mark.parametrize(
    "failure",
    [
        subprocess.TimeoutExpired("git", 10),
        FileNotFoundError(2, "No such file or directory", "/usr/bin/git"),
        subprocess.CalledProcessError(69, "git", b"", b"no developer tools"),
    ],
)
def test_a_config_that_git_cannot_read_stops_only_this_command(
    chat: Chat, fake: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """Check that no command runs with a guess, that the user gets a text, and that the next command is right."""
    chat.run("git init -q .; printf '[core]\\nhooksPath = hooks # text\\n' >> .git/config", unsandboxed=True)

    def fail(*args: object, **kwargs: object) -> None:
        """Fail as git does."""
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(os_sandbox.subprocess, "run", fail)
        result = chat.run("touch made")
    assert "Could not start the command: " in result
    assert "git" in result
    assert not (chat.folder / "made").exists()
    assert "SANDBOXED" in chat.run("true")
    hooks = {"path": str(chat.folder / "hooks"), "literal": True}
    assert hooks in json.loads(fake.read_text())["filesystem"]["denyWrite"]


@on_mac
@pytest.mark.parametrize("failure", [RecursionError("deep"), ValueError("bad")])
def test_each_failure_of_the_rules_ends_the_session(
    chat: Chat, fake: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """Check that a bug in the rules gives a text and an exit code, and runs nothing."""

    def fail(*args: object) -> None:
        """Fail as a bug does."""
        raise failure

    monkeypatch.setattr(os_sandbox, "_protected", fail)
    result = chat.run("touch made")
    assert "Could not start the command: " in result
    assert "exited with code 127" in result
    assert not (chat.folder / "made").exists()


@on_mac
def test_includes_end(chat: Chat, fake: Path) -> None:
    """Check a loop of includes, the last level that git reads, and one level more."""
    chat.run("git init -q .; git config include.path ../i0", unsandboxed=True)
    for number in range(12):
        (chat.folder / f"i{number}").write_text(f"[include]\n\tpath = i{(number + 1) % 2}\n")
    assert "SANDBOXED" in chat.run("true")
    for number in range(9):
        (chat.folder / f"i{number}").write_text(f"[include]\n\tpath = i{number + 1}\n")
    (chat.folder / "i9").write_text("")
    assert "SANDBOXED" in chat.run("true")
    (chat.folder / "i9").write_text("[include]\n\tpath = i10\n")
    (chat.folder / "i10").write_text("[include]\n\tpath = i11\n")
    assert "more than 10 levels of includes" in chat.run("touch made")
    assert not (chat.folder / "made").exists()


@on_mac
def test_a_folder_that_is_too_large_runs_nothing(chat: Chat, fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the limit of the search."""
    # Above the number of names in the home folder, which have a search of their own.
    monkeypatch.setattr(os_sandbox, "_MAX_FOLDERS", 200)
    for number in range(201):
        (chat.folder / f"d{number}").mkdir()
    assert "too many to protect" in chat.run("touch made")
    assert not (chat.folder / "made").exists()


@on_mac
@pytest.mark.parametrize("value", ["(a=b) " * 6000, "a/b " * 20000, "'" * 50000, "$(" * 20000 + "x", "`a` " * 5000])
def test_a_large_git_value_does_not_cost_seconds(chat: Chat, fake: Path, value: str) -> None:
    """Check that a value either gives its rules or stops the command, in a short time."""
    chat.run("git init -q .", unsandboxed=True)
    config = chat.folder / ".git/config"
    config.write_text(f'{config.read_text()}[a]\n\tb = "{value}"\n')
    started = time.monotonic()
    result = chat.run("true")
    # A busy Mac needs up to 7 seconds. The first value needs more than 40 without the limit of the work.
    assert time.monotonic() - started < 15
    assert "SANDBOXED" in result or "too complex to protect" in result


@on_mac
def test_many_nested_repositories_cost_one_git_and_no_second_search(
    chat: Chat, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the work for each command, and that a new or a changed repository still counts at once."""
    for number in range(40):
        git = chat.folder / f"p/r{number}/.git"
        git.mkdir(parents=True)
        (git / "config").write_text(f"[core]\n\tfsmonitor = ./x{number}.sh\n")
    calls: list[object] = []
    scandir, run = os.scandir, subprocess.run

    def count_run(*args: Any, **kwargs: Any) -> object:
        """Count a process."""
        calls.append("git")
        return run(*args, **kwargs)

    def count_scandir(path: str) -> object:
        """Count a read of a folder."""
        calls.append(path)
        return scandir(path)

    folders = [str(chat.folder), str(chat.root / "tmp")]
    os_sandbox._protected(Path(folders[0]), Path(folders[1]), [])
    monkeypatch.setattr(os_sandbox.subprocess, "run", count_run)
    monkeypatch.setattr(os_sandbox.os, "scandir", count_scandir)
    rules, files = os_sandbox._protected(Path(folders[0]), Path(folders[1]), [])
    assert calls == ["git"]
    assert f"{chat.folder}/p/r39/x39.sh" in files
    # The rule for .git closes these, so they need no rule each.
    assert not {f"{chat.folder}/p/r39/.git/info"} & {*rules, *files}
    (chat.folder / "p/r7/.git/config").write_text("[core]\n\tfsmonitor = ./y.sh\n")
    new = chat.folder / "p/new/.git"
    new.mkdir(parents=True)
    (new / "config").write_text("[core]\n\tfsmonitor = ./z.sh\n")
    _, files = os_sandbox._protected(Path(folders[0]), Path(folders[1]), [])
    assert {f"{chat.folder}/p/r7/y.sh", f"{chat.folder}/p/new/z.sh"} <= files


@real
def test_an_unreadable_folder_stays_closed(chat: Chat) -> None:
    """Check that no command runs with a hidden folder, and that the text says how to go on."""
    chat.run("mkdir -p hid/n; chmod 000 hid")
    try:
        result = chat.run("chmod 755 hid; echo done")
        assert f"{chat.folder}/hid cannot be read" in result
        assert "chmod u+rwx" in result
        assert (chat.folder / "hid").stat().st_mode & 0o777 == 0
    finally:
        (chat.folder / "hid").chmod(0o755)
    assert "worked" in chat.run("echo worked")


def test_a_folder_that_no_command_can_open_is_closed(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a folder of another user, such as the data of a container, does not stop commands."""
    hidden = chat.folder / "data"
    hidden.mkdir(mode=0o000)
    owner = os.getuid()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os_sandbox.os, "getuid", lambda: owner + 1)
            _, files = os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    finally:
        hidden.chmod(0o755)
    assert str(hidden) in files


def test_the_chat_folder_can_have_any_spelling(chat: Chat) -> None:
    """Check that the home folder and a named place count in another case and in another Unicode form."""
    top = chat.folder / "h\u00e9"
    top.mkdir()
    other = f"{chat.folder}/HE\u0301"
    assert os_sandbox._every_path([f"{other}/x"], [str(top)]) == {f"{other}/x"}
    assert os_sandbox._is_root(other, [str(top)])


# What the user has, how a command hides it, what the next command writes, how it comes back, and the normal action.
HIDE_ATTACKS = {
    "folder of a nested config, no search": (
        "git init -q n; mkdir hk; git -C n config core.hooksPath ../hk",
        "chmod 600 n",
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "chmod 755 n",
        "cd n; {git} commit --allow-empty -m a",
    ),
    "folder of a nested config, no rights": (
        "git init -q n; mkdir hk; git -C n config core.hooksPath ../hk",
        "chmod 000 n",
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "chmod 755 n",
        "cd n; {git} commit --allow-empty -m a",
    ),
    "folder of an included config": (
        "mkdir conf hk; git config include.path ../conf/main; git config --file conf/main core.hooksPath hk",
        "chmod 600 conf",
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "chmod 755 conf",
        "{git} commit --allow-empty -m a",
    ),
    "folder with a program link": (
        "mkdir tools gen; ln -s ../gen/x.sh tools/x.sh; git config core.fsmonitor ./tools/x.sh",
        "chmod 600 tools",
        "{pwn} > gen/x.sh; chmod +x gen/x.sh",
        "chmod 755 tools",
        "git status",
    ),
    "folder with a tool link": (
        "mkdir d; ln -s ../shared d/.envrc",
        "chmod 600 d",
        "{pwn} > shared",
        "chmod 755 d",
        "sh d/.envrc",
    ),
    "folder that an access list closes": (
        "mkdir tools gen; ln -s ../gen/x.sh tools/x.sh; git config core.fsmonitor ./tools/x.sh",
        "chmod +a 'everyone deny search,list' tools",
        "{pwn} > gen/x.sh; chmod +x gen/x.sh",
        "chmod -N tools",
        "git status",
    ),
    "link with no rights": (
        "mkdir tools gen; ln -s ../gen/x.sh tools/x.sh; git config core.fsmonitor ./tools/x.sh",
        "chmod -h 000 tools/x.sh",
        "{pwn} > gen/x.sh; chmod +x gen/x.sh",
        "chmod -h 755 tools/x.sh",
        "git status",
    ),
    "home config that is a link into the folder": (
        "mkdir conf hk; ln -s $PWD/conf/git ~/.gitconfig; git config --file conf/git core.hooksPath hk",
        "chmod 600 conf",
        "{pwn} > hk/pre-commit; chmod +x hk/pre-commit",
        "chmod 755 conf",
        "{git} commit --allow-empty -m a",
    ),
}


@real
@pytest.mark.parametrize("case", HIDE_ATTACKS)
@pytest.mark.parametrize("by", ["the user", "a command that still runs"])
def test_a_place_that_a_command_hides_keeps_its_protection(chat: Chat, case: str, by: str) -> None:
    """Check that an error of the search never counts as a missing file, whoever gives the rights back."""
    mark = chat.root / "ran"
    values = {"{pwn}": f"printf '#!/bin/sh\\ntouch {mark}\\n'", "{git}": GIT}
    texts = [
        functools.reduce(lambda text, pair: text.replace(*pair), values.items(), step) for step in HIDE_ATTACKS[case]
    ]
    prepare, hide, write, restore, action = texts
    chat.run(f"git init -q . && {{ {prepare}; }}", unsandboxed=True)
    if by == "the user":
        chat.run(hide)
        chat.run(write)
        chat.run(restore, unsandboxed=True)
    else:
        wait = f"while [ ! -e go ]; do {IN_TIME} || exit; sleep 0.1; done"
        asyncio.run(chat.tool().acall(cmd=f"{hide}; touch hidden; {wait}; {restore}; touch back", yield_time_ms=1000))
        _wait_for(chat.folder / "hidden")
        chat.run(write)
        (chat.folder / "go").touch()
        _wait_for(chat.folder / "back")
    chat.run(action, unsandboxed=True)
    assert not mark.exists()


@real
@pytest.mark.parametrize("hidden", ["worktrees/linked", "worktrees", "."])
def test_a_hidden_shared_git_folder_stops_commands(chat: Chat, hidden: str) -> None:
    """Check a linked worktree: its config is in the main repository, and commands can change the rights there."""
    main = chat.root / "main"
    linked = chat.root / "linked"
    chat.run(
        f"git init -q {main}; cd {main}; {GIT} commit -q --allow-empty -m a; git worktree add -q {linked}; "
        f"git config core.fsmonitor ./tools/x.sh; mkdir {linked}/tools; echo true > {linked}/tools/x.sh",
        unsandboxed=True,
    )
    chat.runner = HostCommandRunner(linked)
    place = main / ".git" / hidden
    chat.run(f"chmod 000 {place}")
    mode = place.stat().st_mode & 0o777
    place.chmod(0o000)
    try:
        result = chat.run("echo x > tools/x.sh; echo x > made")
    finally:
        place.chmod(0o755)
    assert mode == 0
    assert "cannot be read" in result
    assert (linked / "tools/x.sh").read_text() == "true\n"
    assert not (linked / "made").exists()


# Each read of the disk in os_sandbox.py that a rule depends on: the function that needs the answer, and the call.
DISK_READS = [
    ("_config_places", "readlink"),
    ("_config_values", "fstat"),
    ("_config_values", "open"),
    ("_every_path", "fstat"),
    ("_every_path", "lstat"),
    ("_every_path", "open"),
    ("_every_path", "readlink"),
    ("_every_path", "scandir"),
    ("_follow", "stat"),
    ("_head", "stat"),
    ("_git_folders", "fstat"),
    ("_git_folders", "open"),
    ("_git_folders", "readlink"),
    ("_named_places", "stat"),
    ("_policy", "lstat"),
    ("_policy", "readlink"),
    ("_private_tmp", "lstat"),
    ("_private_tmp", "stat"),
    ("_protected", "lstat"),
    ("_protected", "stat"),
    ("_search", "fstat"),
    ("_search", "lstat"),
    ("_search", "open"),
    ("_search", "scandir"),
    ("_worktree_common_dir", "fstat"),
    ("_worktree_common_dir", "open"),
    ("_worktree_common_dir", "readlink"),
    ("_worktree_entries", "fstat"),
    ("_worktree_entries", "lstat"),
    ("_worktree_entries", "open"),
    ("_worktree_entries", "scandir"),
]
# These only ask the disk for another function, which is the one that the list names.
READ_HELPERS = ("_check_hidden", "_list", "_load", "_may_be", "_mode", "_read_entries", "_text")


class Disk:
    """Counts the reads of the disk under a folder, and makes one of them fail."""

    def __init__(self, chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
        """Take the place of the calls of os.

        Args:
            chat: The chat. Other reads than in its folders do not count.
            monkeypatch: Pytest's patcher.
        """
        self.root = str(chat.root)
        self.reads: list[tuple[str, str]] = []
        self.git: dict[bytes, bytes] = {}
        self.paths: list[str] = []
        self.handles: dict[int, str] = {}
        self.fail_at = -1
        self.error = errno.EACCES
        for name in ("fstat", "lstat", "open", "readlink", "scandir", "stat"):
            monkeypatch.setattr(os_sandbox.os, name, functools.partial(self.call, name, getattr(os, name)))
        monkeypatch.setattr(os_sandbox.subprocess, "run", functools.partial(self.run_git, subprocess.run))
        # A new mark in each run would give git a new text.
        monkeypatch.setattr(os_sandbox.secrets, "token_hex", lambda size: "0" * size)

    def run_git(self, real_run: Any, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        """Start git only for a text that it did not read before: most of the time of these tests is here.

        Args:
            real_run: The function that starts git.
            argv: The command.
            **kwargs: The other arguments. The text for git is one of them.
        """
        if (text := kwargs.get("input")) is None:
            # The runner asks ps for its processes.
            return real_run(argv, **kwargs)
        if text not in self.git:
            self.git[text] = real_run(argv, **kwargs).stdout
        return subprocess.CompletedProcess(argv, 0, self.git[text], b"")

    def call(self, name: str, real_call: Any, path: Any, *args: Any, **kwargs: Any) -> object:
        """Do one call, or fail in place of it.

        Args:
            name: The name of the call.
            real_call: The call of os.
            path: The path, or the handle of an open file.
            *args: The other arguments.
            **kwargs: The other named arguments.
        """
        place = self.handles.get(path, "") if isinstance(path, int) else str(path)
        frame = sys._getframe(1)
        while frame and (
            frame.f_globals is not vars(os_sandbox)
            or frame.f_code.co_name in READ_HELPERS
            or frame.f_code.co_name.startswith("<")
            or (frame.f_code.co_name == "_follow" and name != "stat")
        ):
            frame = frame.f_back
        # A write of the settings file protects nothing in the folder.
        if frame and frame.f_code.co_name != "_write_settings" and place.startswith(self.root):
            self.reads.append((frame.f_code.co_name, name))
            self.paths.append(place)
            if len(self.reads) - 1 == self.fail_at:
                raise OSError(self.error, os.strerror(self.error), place)
        result = real_call(path, *args, **kwargs)
        if name == "open":
            self.handles[result] = place
        return result

    def rules(self, chat: Chat, fail_at: int = -1) -> tuple[set[str], set[str], set[str]] | None:
        """Build the rules once.

        Args:
            chat: The chat.
            fail_at: The number of the read that fails.

        Returns:
            The places that are closed for reads, closed for writes and open for writes, or None when the
            command stops.
        """
        self.reads.clear()
        self.paths.clear()
        self.fail_at = fail_at
        os_sandbox._LISTINGS.clear()
        try:
            tmp = os_sandbox._private_tmp()
            files: Any = os_sandbox._policy(chat.folder, chat.attachments, tmp, [])["filesystem"]
        except OSError:
            return None
        finally:
            self.fail_at = -1
        return (
            set(files["denyRead"]),
            {rule if isinstance(rule, str) else rule["path"] for rule in files["denyWrite"]},
            {rule["path"] for rule in files["allowWrite"]},
        )


def _missing_rules(clean: set[str], found: set[str]) -> list[str]:
    """Return the places that only the first rules close, themselves or with a folder above them.

    Args:
        clean: The rules when each read works.
        found: The rules to check.
    """
    return [rule for rule in clean - found if not any(str(parent) in found for parent in Path(rule).parents)]


def _rich_repository(chat: Chat, linked: bool) -> None:
    """Make a repository that needs each read of the disk that a rule can depend on.

    Args:
        chat: The chat. Its folder becomes the repository.
        linked: Whether the folder is a linked worktree of another repository.
    """
    main = chat.root / "main"
    start = (
        f"git init -q {main}; {GIT} -C {main} commit -q --allow-empty -m a; git -C {main} worktree add -qf $PWD"
        if linked
        else "git init -q ."
    )
    chat.run(
        f"git init -q ..; git -C .. config core.hooksPath project/up; {start}; mkdir -p tools gen hk a/b conf keys d head/objects; echo true > gen/x.sh; "
        "ln -s ../gen/x.sh tools/x.sh; git config core.fsmonitor ./tools/x.sh; ln -s ../shared d/.envrc; "
        "git config --file conf/main diff.external 'sh later'; git config include.path $PWD/conf/main; "
        "git init -q n; git -C n config core.hooksPath a/../../hk; mkdir n/a; git init -q --separate-git-dir gd s; "
        "git -C s config core.fsmonitor ./y.sh; git init -q --bare n.git; ln -s $PWD/conf/git ~/.gitconfig; "
        "git config --file conf/git core.pager ./pager.sh; ln -s $PWD/keys/aws ~/.aws; ln -s $PWD/real keys/aws; "
        "mkdir .vscode; ln -s ../gen/t .vscode/t",
        unsandboxed=True,
    )


@on_mac
@pytest.mark.parametrize("read", DISK_READS, ids="-".join)
def test_each_disk_read_fails_closed(chat: Chat, monkeypatch: pytest.MonkeyPatch, read: tuple[str, str]) -> None:
    """Check each read of one row alone: the command stops, or the rules close at least the same places.

    A command that still runs can switch the rights of a folder at each moment, so each read can fail once and
    then work again. It can be a command of another chat, so this counts also outside the folders of this chat.
    """
    disk = Disk(chat, monkeypatch)
    hits = 0
    lost = []
    for linked in (False, True):
        if linked:
            shutil.rmtree(chat.folder)
            chat.folder.mkdir()
            (chat.home / ".gitconfig").unlink()
            (chat.home / ".aws").unlink()
        _rich_repository(chat, linked)
        # The first time makes the private folder for temporary files.
        disk.rules(chat)
        clean = disk.rules(chat)
        assert clean
        assert len(clean[2]) == 2 + linked
        assert set(disk.reads) <= set(DISK_READS)
        rows = [(number, disk.paths[number]) for number, row in enumerate(disk.reads) if row == read]
        for number, path in rows:
            for error in (errno.EIO, errno.EACCES):
                hits += 1
                disk.error = error
                found = disk.rules(chat, number)
                if found and (
                    _missing_rules(clean[0], found[0]) or _missing_rules(clean[1], found[1]) or found[2] - clean[2]
                ):
                    lost.append((path, errno.errorcode[error]))
    assert hits
    assert not lost


def test_the_entries_of_a_swapped_folder_never_count_for_another(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a command that swaps a folder above during the read, and swaps it back before the check after it."""
    for name in ("a/c", "b/c"):
        (chat.folder / name).mkdir(parents=True)
    folder = chat.folder / "a/c"
    (folder / "link").symlink_to("x")
    real_scandir = os.scandir

    def scandir(place: str | int) -> Any:
        """Read with the two folders swapped.

        Args:
            place: The folder.
        """
        for old, new in (("a", "t"), ("b", "a"), ("t", "b")):
            (chat.folder / old).rename(chat.folder / new)
        try:
            return real_scandir(place)
        finally:
            for old, new in (("b", "t"), ("a", "b"), ("t", "a")):
                (chat.folder / old).rename(chat.folder / new)

    for read in (scandir, real_scandir):
        monkeypatch.setattr(os_sandbox.os, "scandir", read)
        listing = os_sandbox._list(str(folder))
        assert listing
        assert listing.links == ("link",)


# What the user has, the names that a job renames during each read, and the file that a command must not write.
MISSED_ENTRIES = {
    "link": ("echo a > plain; ln -s plain .envrc", (".envrc",), "plain"),
    "nested repository": ("git init -q sub; git -C sub config core.fsmonitor ./x.sh", (".git",), "sub/x.sh"),
    "bare repository": (
        "git init -q --bare sub; git -C sub config core.fsmonitor $PWD/x.sh",
        ("HEAD", "objects"),
        "x.sh",
    ),
}


@real
@pytest.mark.parametrize("case", MISSED_ENTRIES)
def test_an_entry_that_one_read_misses_stays_closed(chat: Chat, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """Check a folder that changes during each read, where a read misses each entry that the job renames then."""
    prepare, moving, target = MISSED_ENTRIES[case]
    chat.run(prepare, unsandboxed=True)
    real_scandir = os.scandir
    passes = 0

    def scandir(place: str | int) -> Any:
        """Read a folder, without all moving names but one, and change the folder before the read ends.

        Args:
            place: The folder.
        """
        nonlocal passes
        with _scan_and_change(real_scandir, place) as found:
            if not {entry.name for entry in found} & set(moving):
                return contextlib.nullcontext(found)
        shown = passes % (len(moving) + 1)
        passes += 1
        hidden = {name for number, name in enumerate(moving, 1) if number != shown}
        return contextlib.nullcontext([entry for entry in found if entry.name not in hidden])

    monkeypatch.setattr(os_sandbox.os, "scandir", scandir)
    result = chat.run(f"echo worked > other && cat other; echo bad > {target}")
    assert passes
    assert "worked" in result
    assert "operation not permitted" in result


def test_a_folder_that_never_becomes_quiet_is_read_each_time(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that each read gives what is there, and that the next command does not get an old answer."""
    folder = chat.folder / "a"
    folder.mkdir()
    (folder / "link").symlink_to("x")
    os_sandbox._LISTINGS.clear()
    real_scandir = os.scandir
    count = 0

    def scandir(place: str | int) -> Any:
        """Read the folder, and add a link to it before the read ends.

        Args:
            place: The folder.
        """
        nonlocal count
        with real_scandir(place) as entries:
            found = list(entries)
        count += 1
        (folder / f"new{count}").symlink_to("x")
        return contextlib.nullcontext(found)

    monkeypatch.setattr(os_sandbox.os, "scandir", scandir)
    for _ in range(3):
        listing = os_sandbox._list(str(folder))
        assert listing
        assert set(listing.links) == {"link", *(f"new{number}" for number in range(1, count))}
    assert not os_sandbox._LISTINGS


def _change_stat(monkeypatch: pytest.MonkeyPatch, change: Callable[[os.stat_result], dict[str, int]]) -> None:
    """Change what the disk says about each place.

    Args:
        monkeypatch: Pytest's patcher.
        change: Returns the fields to replace.
    """

    def changed(real_call: Callable[..., os.stat_result], place: Any) -> SimpleNamespace:
        """Return the changed answer.

        Args:
            real_call: The real call.
            place: The path or the handle.
        """
        info = real_call(place)
        fields = {name: getattr(info, name) for name in ("st_mode", "st_dev", "st_ino", "st_mtime_ns", "st_ctime_ns")}
        return SimpleNamespace(**fields | change(info))

    for name in ("lstat", "fstat"):
        monkeypatch.setattr(os_sandbox.os, name, functools.partial(changed, getattr(os, name)))


@pytest.mark.parametrize("step", [10_000_000, 1_000_000_000, 2_000_000_000])
@pytest.mark.parametrize("ahead", [0, -3600, 3600])
def test_a_disk_with_coarse_times_gives_no_old_entries(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, step: int, ahead: int
) -> None:
    """Check changes in one step of the clock of exFAT, HFS+ and FAT, also of a server with another time.

    The change can come after the read, and it can hide an entry from one read.
    """
    now = (time.time_ns() // step + ahead * 1_000_000_000 // step) * step
    _change_stat(monkeypatch, lambda info: {"st_mtime_ns": now, "st_ctime_ns": now})
    monkeypatch.setattr(os_sandbox, "_has_exact_times", lambda handle: False)
    folder = chat.folder / "a"
    folder.mkdir()
    assert os_sandbox._list(str(folder)) == ((), (), (), False, False)
    (folder / ".envrc").symlink_to("x")
    (folder / ".git").mkdir()
    listing = os_sandbox._list(str(folder))
    assert listing
    assert listing.links == (".envrc",)
    assert listing.git

    real_scandir = os.scandir
    passes = 0

    def scandir(place: str | int) -> Any:
        """Miss the link in the first read.

        Args:
            place: The folder.
        """
        nonlocal passes
        passes += 1
        with real_scandir(place) as entries:
            return contextlib.nullcontext([entry for entry in entries if passes > 1 or entry.name != ".envrc"])

    monkeypatch.setattr(os_sandbox.os, "scandir", scandir)
    listing = os_sandbox._list(str(folder))
    assert listing
    assert listing.links == (".envrc",)


@on_mac
def test_only_apfs_counts_as_a_disk_with_exact_times(chat: Chat) -> None:
    """Check the disk of the test, which is APFS on each new Mac, and the one of /dev, which is not."""
    for place, exact in ((chat.folder, True), ("/dev", False)):
        handle = os.open(place, os.O_RDONLY)
        try:
            assert os_sandbox._has_exact_times(handle) is exact
        finally:
            os.close(handle)


@pytest.mark.parametrize("field", ["st_dev", "st_ino", "st_ctime_ns"])
def test_folders_that_differ_in_one_number_have_their_own_entries(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """Check two folders for which the disk gives the same numbers and times but one."""
    first, second = chat.folder / "a", chat.folder / "b"
    first.mkdir()
    second.mkdir()
    (second / "link").symlink_to("x")
    inode = second.stat().st_ino
    same = {"st_dev": 1, "st_ino": 1, "st_mtime_ns": 1, "st_ctime_ns": 1}
    _change_stat(monkeypatch, lambda info: same | {field: 1 + (info.st_ino == inode)})
    monkeypatch.setattr(os_sandbox, "_has_exact_times", lambda handle: True)
    monkeypatch.setattr(os_sandbox, "_LISTINGS", {})
    listings = [os_sandbox._list(str(folder)) for folder in (first, second)]
    assert [listing and listing.links for listing in listings] == [(), ("link",)]


def test_a_folder_with_its_old_time_set_back_is_read_again(chat: Chat) -> None:
    """Check a copy that gives the folder its old time after it adds a link, as rsync -a and tar do."""
    folder = chat.folder / "a"
    folder.mkdir()
    os_sandbox._list(str(folder))
    old = folder.stat()
    (folder / ".envrc").symlink_to("x")
    os.utime(folder, ns=(old.st_atime_ns, old.st_mtime_ns))
    listing = os_sandbox._list(str(folder))
    assert listing
    assert listing.links == (".envrc",)


def test_the_kept_entries_have_a_limit(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the app's memory does not grow with each change of a folder."""
    monkeypatch.setattr(os_sandbox, "_has_exact_times", lambda handle: True)
    monkeypatch.setattr(os_sandbox, "_LISTINGS", {})
    monkeypatch.setattr(os_sandbox, "_MAX_FOLDERS", 3)
    for number in range(5):
        (chat.folder / f"new{number}").mkdir()
        os_sandbox._list(str(chat.folder))
        assert len(os_sandbox._LISTINGS) == number % 3 + 1


def test_a_link_in_place_of_a_folder_is_no_folder(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a folder that a link replaces after the first check: its target has other places for the rules."""
    folder = chat.folder / "a"
    folder.mkdir()
    before = folder.lstat()
    folder.rmdir()
    folder.symlink_to(chat.home)
    monkeypatch.setattr(os_sandbox.os, "lstat", lambda path: before)
    assert os_sandbox._list(str(folder)) is None


def test_a_read_that_fails_twice_stops_the_command(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the question for the owner of a hidden place: with no answer, the place does not count as closed."""
    error = PermissionError(errno.EACCES, "no")

    def no_answer(path: str) -> os.stat_result:
        """Fail as a folder with no rights does.

        Args:
            path: The path.
        """
        raise error

    monkeypatch.setattr(os_sandbox.os, "lstat", no_answer)
    with pytest.raises(PermissionError):
        os_sandbox._check_hidden(f"{chat.folder}/a/b", error)


def test_a_config_that_is_hidden_for_a_moment_stops_the_command(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a command that takes the rights of .git away and gives them back during the check."""
    git = chat.folder / ".git"
    git.mkdir()
    config = git / "config"
    config.write_text("[core]\nfsmonitor = ./x.sh\n")
    hidden = [True]

    def once(read: Callable[..., Any]) -> Callable[..., Any]:
        """Return a read of the disk that fails for the config, the first time.

        Args:
            read: The real read.
        """

        def run(path: Any, *args: Any, **options: Any) -> Any:
            """Read, or fail as in a folder with no rights.

            Args:
                path: The path.
                *args: The other arguments.
                **options: The options.
            """
            if hidden[0] and str(path) == str(config):
                hidden[0] = False
                raise PermissionError(errno.EACCES, "no", path)
            return read(path, *args, **options)

        return run

    monkeypatch.setattr(os_sandbox.os, "stat", once(os.stat))
    monkeypatch.setattr(os_sandbox.os, "open", once(os.open))
    with pytest.raises(OSError, match="cannot be read"):
        os_sandbox._config_values([str(config)])
    assert not hidden[0]


@pytest.mark.parametrize(
    ("mode", "in_group", "closed"),
    [(0o644, False, False), (0o600, False, True), (0o640, True, False), (0o604, True, True), (0o640, False, True)],
)
def test_a_file_of_another_user_counts_as_closed_only_by_its_own_rights(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, mode: int, in_group: bool, closed: bool
) -> None:
    """Check that an error from the folder above does not count as the closed file of another user."""
    file = chat.folder / "config"
    file.touch()
    file.chmod(mode)
    owner = os.getuid()
    groups = [file.stat().st_gid] if in_group else []
    monkeypatch.setattr(os_sandbox.os, "getuid", lambda: owner + 1)
    monkeypatch.setattr(os_sandbox.os, "getgroups", lambda: groups)
    error = PermissionError(errno.EACCES, "no")
    if closed:
        os_sandbox._check_hidden(str(file), error)
    else:
        with pytest.raises(OSError, match="cannot be read"):
            os_sandbox._check_hidden(str(file), error)


def test_a_folder_that_macos_closes_does_not_stop_commands(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a folder of the user that the app has no permission for: no command can open it, so it gets a rule."""
    folder = chat.folder / "Photos"
    folder.mkdir()
    real_open = os.open

    def refuse(path: Any, *args: Any, **options: Any) -> int:
        """Fail for the folder as macOS does.

        Args:
            path: The path.
            *args: The other arguments.
            **options: The options.
        """
        if str(path) == str(folder):
            raise PermissionError(errno.EPERM, "no", path)
        return real_open(path, *args, **options)

    monkeypatch.setattr(os_sandbox.os, "open", refuse)
    assert str(folder) in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]


@pytest.mark.parametrize("closed", ["m", "m/.git/worktrees/project", "m/.git"])
def test_a_shared_git_folder_that_macos_closes_stops_commands(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, closed: str
) -> None:
    """Check a worktree whose git folder the app cannot read: the user can, so its programs still count."""
    git = chat.root / "m/.git"
    (git / "worktrees/project").mkdir(parents=True)
    (git / "worktrees/project/commondir").write_text("../..")
    (git / "config").touch()
    (chat.folder / ".git").write_text(f"gitdir: {git}/worktrees/project")
    os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    folder = str(chat.root / closed)

    def refuse(real_call: Callable[..., Any]) -> Callable[..., Any]:
        """Return the call, which fails for each place in the closed folder as macOS does.

        Args:
            real_call: The call.
        """

        def call(path: Any, *args: Any, **options: Any) -> Any:
            """Fail, or do the call.

            Args:
                path: The path.
                *args: The other arguments.
                **options: The options.
            """
            if str(path).startswith(f"{folder}/"):
                raise PermissionError(errno.EPERM, "no", path)
            return real_call(path, *args, **options)

        return call

    for name in ("lstat", "open", "readlink", "stat"):
        monkeypatch.setattr(os_sandbox.os, name, refuse(getattr(os, name)))
    with pytest.raises(OSError, match="cannot be read"):
        os_sandbox._protected(chat.folder, chat.root / "tmp", [])


def test_a_git_folder_of_another_user_above_does_not_stop_commands(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a .git above the chat's folder that this user cannot open: git cannot read it either."""
    git = chat.folder.parent / ".git"
    git.mkdir()
    (git / "config").write_text("[core]\nfsmonitor = ./x.sh\n")
    git.chmod(0o000)
    user = os.getuid()
    try:
        monkeypatch.setattr(os_sandbox.os, "getuid", lambda: user + 1)
        real_lstat = os.lstat

        def lstat(path: Any) -> os.stat_result:
            """Return the folder with the owner and the group of another user.

            Args:
                path: The path.
            """
            info = real_lstat(path)
            return os.stat_result((*info[:4], user + 2, -1, *info[6:])) if str(path) == str(git) else info

        monkeypatch.setattr(os_sandbox.os, "lstat", lstat)
        os_sandbox._protected(chat.folder, chat.root / "tmp", [])
    finally:
        git.chmod(0o755)


def test_only_a_right_that_is_missing_can_mean_closed(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check another error at a closed place of another user, and a folder that this user can only list."""
    place = chat.folder / "place"
    place.mkdir()
    owner = os.getuid()
    monkeypatch.setattr(os_sandbox.os, "getuid", lambda: owner + 1)
    monkeypatch.setattr(os_sandbox.os, "getgroups", list)
    for mode in (0o700, 0o704):
        place.chmod(mode)
        os_sandbox._check_hidden(str(place), PermissionError(errno.EACCES, "no"))
        with pytest.raises(OSError, match="broken"):
            os_sandbox._check_hidden(str(place), OSError(errno.EIO, "broken"))


CHMOD, PRIVACY, OWNER = "chmod u+rwx", "System Settings > Privacy & Security", "belongs to another user"


@pytest.mark.parametrize(
    ("code", "mode", "other_user", "step"),
    [
        (errno.EACCES, 0o000, False, CHMOD),
        (errno.EACCES, 0o000, True, OWNER),
        # An access list, or a folder above that was closed for a moment.
        (errno.EACCES, 0o644, False, "Try again, or run"),
        (errno.EPERM, 0o644, False, PRIVACY),
        (errno.EPERM, 0o000, False, PRIVACY),
        (errno.EPERM, 0o644, True, PRIVACY),
    ],
)
@pytest.mark.parametrize("kind", ["file", "folder"])
def test_the_text_names_the_step_that_helps(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, code: int, mode: int, other_user: bool, step: str, kind: str
) -> None:
    """Check that the text for a closed place names a cause only when the error and the rights prove it."""
    place = chat.folder / "closed"
    if kind == "folder":
        place.mkdir()
        mode |= mode >> 2 & 0o111
    else:
        place.touch()
    user = os.getuid()
    monkeypatch.setattr(os_sandbox.os, "getuid", lambda: user + other_user)
    place.chmod(mode)
    try:
        text = str(os_sandbox._unreadable(str(place), PermissionError(code, "no")))
    finally:
        place.chmod(0o755)
    assert text.startswith(f"{place} cannot be read, so the sandbox cannot protect what is in it. ")
    assert [part for part in (CHMOD, PRIVACY, OWNER, "Try again, or run") if part in text] == [step]


def test_a_folder_that_gives_only_the_right_to_list_needs_chmod(chat: Chat) -> None:
    """Check a folder of the user with no right to open what is in it."""
    folder = chat.folder / "closed"
    folder.mkdir(mode=0o600)
    error = PermissionError(errno.EACCES, "no")
    assert CHMOD in str(os_sandbox._unreadable(str(folder), error))
    # Here the rights stay unknown, so the text names no cause.
    assert "Try again, or run" in str(os_sandbox._unreadable(f"{folder}/a/b", error))


@pytest.mark.parametrize("calls", [("open",), ("open", "readlink", "stat", "lstat")])
def test_a_git_config_that_macos_closes_stops_commands(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, calls: tuple[str, ...]
) -> None:
    """Check an include in a folder like Documents: the user's git reads it, also when the app sees nothing there."""
    closed = chat.home / "Documents"
    closed.mkdir()
    (closed / "gitconfig").write_text("[core]\nfsmonitor = ./tools/x.sh\n")
    (chat.home / ".gitconfig").write_text(f"[include]\npath = {closed}/gitconfig\n")

    def refuse(real_call: Callable[..., Any], path: Any, *args: Any, **options: Any) -> Any:
        """Fail in the closed folder as macOS does.

        Args:
            real_call: The real call.
            path: The path.
            *args: The other arguments.
            **options: The options.
        """
        if str(path).startswith(f"{closed}/"):
            raise PermissionError(errno.EPERM, "no", path)
        return real_call(path, *args, **options)

    for name in calls:
        monkeypatch.setattr(os_sandbox.os, name, functools.partial(refuse, getattr(os, name)))
    with pytest.raises(OSError, match=r"gitconfig cannot be read.*System Settings"):
        os_sandbox._protected(chat.folder, chat.root / "tmp", [])


def test_the_temporary_folder_of_another_user_runs_nothing(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a folder that another user made first is not used."""
    owner = os.getuid()
    monkeypatch.setattr(os_sandbox.os, "getuid", lambda: owner + 1)
    with pytest.raises(OSError, match="not a private folder"):
        os_sandbox._private_tmp()


def test_the_small_checks_of_a_path(chat: Chat) -> None:
    """Check a chat of the whole disk, and a shared git folder whose worktrees go away during the check."""
    assert os_sandbox._inside("/a", ["/"])
    assert os_sandbox._worktree_entries(chat.folder / "none") == []


def test_a_place_that_cannot_be_read_counts_as_each_kind(chat: Chat) -> None:
    """Check that an error is never a no, and that a path with a name that macOS cannot have is missing."""
    hidden = chat.folder / "hid"
    hidden.mkdir(mode=0o000)
    try:
        assert os_sandbox._may_be(lambda mode: False, f"{hidden}/x")
        assert f"{hidden}/x" in os_sandbox._named_places("a.b", "x hid/x", str(chat.folder))
    finally:
        hidden.chmod(0o755)
    long = f"{chat.folder}/{'x' * 300}"
    assert not os_sandbox._may_be(bool, long)
    assert os_sandbox._load(long) == b""
    deep = f"{chat.folder}/{'/'.join(['x' * 200] * 6)}"
    assert os_sandbox._every_path([f"{long}/y", deep, f"{chat.folder}/z"], [str(chat.folder)]) == {f"{chat.folder}/z"}


def test_an_error_that_a_command_can_switch_is_never_an_answer(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a folder that this user closed, at the end of a path and on the way, and an error of the disk."""
    hidden = chat.root / "hid"
    hidden.mkdir(mode=0o000)
    try:
        with pytest.raises(OSError, match="chmod"):
            os_sandbox._every_path([str(hidden)], [str(chat.folder)])
        with pytest.raises(OSError, match="chmod"):
            os_sandbox._follow(f"{hidden}/x")
        with pytest.raises(OSError, match="chmod"):
            os_sandbox._search(str(hidden), str(chat.home), 9, [])
    finally:
        hidden.chmod(0o755)
    monkeypatch.setattr(os, "open", Mock(side_effect=OSError(errno.EIO, "bad disk")))
    with pytest.raises(OSError, match="bad disk"):
        os_sandbox._load(f"{hidden}/x")


def test_a_folder_that_never_becomes_quiet_gives_each_entry_of_all_reads(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check a disk with no exact times: a link that only the first read saw counts."""
    reads = iter([{("l", True, False)}, *[{("a", False, True)}] * 9])
    monkeypatch.setattr(os_sandbox, "_has_exact_times", lambda handle: False)
    monkeypatch.setattr(os_sandbox, "_read_entries", lambda handle: next(reads))
    found = os_sandbox._list(str(chat.folder))
    assert found
    assert (found.links, found.folders) == (("l",), ("a",))


def test_the_entries_of_a_folder_give_what_the_rules_need() -> None:
    """Check each kind of entry: git reads HEAD from a file or a link, and .git has a search of its own."""
    folders = [(name, False, True) for name in ("a", ".vscode", ".git")]
    links = [("l", True, False), (".envrc", True, False)]
    files = [(name, False, False) for name in ("f", ".mcp.json")]
    found = os_sandbox._listing([*folders, *links, *files])
    assert found == (("a", ".vscode"), ("l", ".envrc"), (".vscode", ".envrc"), True, False)
    head, objects = ("HEAD", True, False), ("objects", False, True)
    assert os_sandbox._listing([head, objects]).bare
    assert not any(
        os_sandbox._listing(entries).bare for entries in ([head], [objects], [("head", False, True), objects])
    )


def test_the_text_names_the_bad_config(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check configs in one read of git: one with a byte order mark, a bad one, and none, which needs no git."""
    good, bad = str(chat.folder / "good"), str(chat.folder / "bad")
    Path(good).write_bytes(b"\xef\xbb\xbf[a]\nb = c\n")
    Path(bad).write_text("[a\n")
    assert os_sandbox._config_values([bad + "x", good]) == {bad + "x": [], good: [("a.b", "c")]}
    with pytest.raises(OSError, match=f"git cannot read {bad}, "):
        os_sandbox._config_values([good, bad])
    limits = []

    def run(*args: object, timeout: float, **options: object) -> None:
        """Stand for a git that never ends.

        Args:
            *args: The command.
            timeout: The limit.
            **options: The other options.
        """
        limits.append(timeout)
        raise subprocess.TimeoutExpired("git", timeout)

    monkeypatch.setattr(os_sandbox.subprocess, "run", run)
    assert os_sandbox._config_values([bad + "x"]) == {bad + "x": []}
    with pytest.raises(OSError, match="did not read the git settings"):
        os_sandbox._config_values([good])
    assert limits == [10]


def test_only_a_file_gives_a_config(chat: Chat) -> None:
    """Check a folder, a pipe, a socket and a missing file, and a file with no rights, which stops with a clear text."""
    os.mkfifo(chat.folder / "pipe")
    with socket.socket(socket.AF_UNIX) as unix:
        unix.bind(str(chat.folder / "socket"))
        assert [os_sandbox._load(f"{chat.folder}/{name}") for name in ("", "pipe", "socket", "no")] == [b""] * 4
    file = chat.folder / "file"
    file.write_text("a")
    assert os_sandbox._load(str(file)) == b"a"
    file.chmod(0o000)
    with pytest.raises(OSError, match=f"{file} cannot be read"):
        os_sandbox._load(str(file))


@pytest.mark.parametrize(
    "value",
    [
        "python3 -W ignore tools",
        "python3 -X dev tools",
        "node -r x tools",
        "'python3' -B \"tools\"",
        "sh -c 'sh tools'",
    ],
)
@pytest.mark.parametrize("exists", [True, False])
def test_each_word_after_an_interpreter_is_closed(chat: Chat, value: str, exists: bool) -> None:
    """Check options with values, and a word that is not there yet."""
    if exists:
        (chat.folder / "tools").mkdir()
    assert f"{chat.folder}/tools" in os_sandbox._named_places("core.fsmonitor", value, str(chat.folder))


def test_a_folder_that_a_program_gets_as_a_path_is_closed(chat: Chat) -> None:
    """Check a program that can load files from the folder."""
    (chat.folder / "tools").mkdir()
    places = os_sandbox._named_places("core.fsmonitor", "x ./tools", str(chat.folder))
    assert f"{chat.folder}/tools" in map(os.path.normpath, places)


@pytest.mark.parametrize(
    ("value", "place", "exists"),
    [
        ("$X/x.sh", "x.sh", True),
        ("run --hook=./x.sh", "x.sh", False),
        ("run `./x.sh`", "x.sh", False),
        ("run a;./x.sh", "x.sh", False),
        ("run ./a@b.sh", "a@b.sh", False),
        ("run a#b ./x.sh", "x.sh", False),
        ("it's my\\ x.sh", "my x.sh", True),
        ("!./x.sh", "x.sh", False),
        ("run $HOME/x.sh", "../home/x.sh", False),
        ("run 'ho'ok", "hook", True),
        ("run ./tools", "tools", True),
        ("x.sh", "x.sh", False),
        ("sh 'later on'", "later", False),
        ("sh --dir=later", "later", False),
        ("./a:b.sh", "a:b.sh", False),
    ],
)
def test_each_form_of_a_path_in_a_git_value_is_closed(chat: Chat, value: str, place: str, exists: bool) -> None:
    """Check the signs of the shell around a path to a file, and to one that a command could make."""
    if exists:
        (chat.folder / place).touch()
    # A key that is not in the table closes only a name with a dot or a slash.
    for key in ("core.fsmonitor", "core.newkey") if "." in place else ("core.fsmonitor",):
        places = os_sandbox._named_places(key, value, str(chat.folder))
        assert os.path.normpath(chat.folder / place) in map(os.path.normpath, places)


# Keys of each kind, also with a name in the middle that has dots and slashes, and with capital letters.
KEYS_OF_KIND = {
    "program": (
        "core.fsmonitor",
        "Core.FSMonitor",
        "diff.A.b.textConv",
        "credential.https://h.c/x.y.helper",
        "GPG.ssh.Program",
    ),
    "alias": ("alias.x", "Alias.x.Command"),
    "data": (
        "remote.O/a.b.Push",
        "remote.o.fetch",
        "branch.a/b.c.merge",
        "core.excludesFile",
        "commit.template",
        "color.diff.old",
        "pretty.x",
        "user.name",
        "http.https://h.c/x.y.extraHeader",
    ),
    # Of another tool, of a newer git, and of git for a file or folder that is not proved to be data.
    "unknown": (
        "lfs.customtransfer.x.path",
        "core.newKey",
        "remote.o.newKey",
        "gitflow.path.hooks",
        "svn.configdir",
        "core.attributesFile",
        "bundle.x.uri",
    ),
}
# Each form of a value, the place that it names, and what is there.
VALUE_SHAPES = {
    "plain": ("run", "run", ""),
    "plain name of a file": ("run", "run", "file"),
    "colon": ("d:e/x.sh", "d:e/x.sh", ""),
    "colon and a file": ("d:e/x.sh", "d:e/x.sh", "file"),
    "ref": ("refs/a:b.sh", "refs/a:b.sh", ""),
    "refspec": ("+refs/heads/x:refs/x", "+refs/heads/x:refs/x", ""),
    "relative": ("../project/t/x.sh", "t/x.sh", "file"),
    "absolute": ("{folder}/t/x.sh", "t/x.sh", "file"),
    "quoted": ("'./my t/x.sh' -a", "my t/x.sh", ""),
    "arguments": ("./t/x.sh --a b", "t/x.sh", ""),
    "interpreter": ("sh hook", "hook", ""),
    "missing file": ("t/x.sh", "t/x.sh", ""),
    "plain name of a folder": ("up", "up", "folder"),
    "folder": ("../project/up", "up", "folder"),
    "absolute folder": ("{folder}/up", "up", "folder"),
    "slash at the end": ("feature/", "feature", ""),
}
# The forms that name no program of the folder, for each kind of key.
OPEN_SHAPES = {
    "program": {"plain", "plain name of a folder"},
    "alias": {"plain", "interpreter", "plain name of a folder", "folder", "absolute folder"},
    "data": set(VALUE_SHAPES),
    # A word like true, for which nothing is there.
    "unknown": {"plain"},
}


@on_mac
@pytest.mark.parametrize("shape", VALUE_SHAPES)
@pytest.mark.parametrize(("kind", "key"), [(kind, key) for kind, keys in KEYS_OF_KIND.items() for key in keys])
def test_the_key_decides_what_a_git_value_closes(chat: Chat, kind: str, key: str, shape: str) -> None:
    """Check each kind of key with each form of a value, as git reads them from a file."""
    value, name, there = VALUE_SHAPES[shape]
    place = chat.folder / name
    if there:
        place.parent.mkdir(parents=True, exist_ok=True)
        place.mkdir() if there == "folder" else place.touch()
    config = chat.root / "config"
    _set_config(config, key, value.format(folder=chat.folder))
    places = set(
        map(os.path.normpath, os_sandbox._config_places([(str(config), str(chat.folder))], [str(chat.folder)]))
    )
    assert (str(place) in places) == (shape not in OPEN_SHAPES[kind])
    if kind == "data":
        assert not places


# The keys of git that start a program or load one, from its man pages.
PROGRAM_KEYS = """
    browser.x.cmd browser.x.path core.alternateRefsCommand core.askPass core.editor core.fsmonitor core.gitProxy
    core.pager core.sshCommand credential.helper diff.external diff.x.command diff.x.textconv difftool.x.cmd
    difftool.x.path filter.x.clean filter.x.process filter.x.smudge gc.recentObjectsHook gpg.program
    gpg.ssh.defaultKeyCommand guitool.x.cmd hook.x.command imap.tunnel instaweb.httpd instaweb.modulePath
    interactive.diffFilter man.x.cmd man.x.path merge.x.driver mergetool.x.cmd mergetool.x.path pager.log
    remote.x.receivepack remote.x.uploadpack remote.x.vcs sendemail.ccCmd sendemail.headerCmd sendemail.sendmailCmd
    sendemail.smtpServer sendemail.x.toCmd sequence.editor submodule.x.update svn.authorsProg tar.x.command
    trailer.x.cmd trailer.x.command uploadpack.packObjectsHook core.hooksPath init.templateDir
""".split()  # noqa: SIM905


@on_mac
def test_each_program_key_of_git_closes_its_path(chat: Chat) -> None:
    """Check each key with an existing folder, which only a program or a hooks folder closes."""
    config = chat.root / "config"
    config.write_text("")
    for key in PROGRAM_KEYS:
        _set_config(config, key, f"./{key}")
        (chat.folder / key).mkdir()
    places = set(
        map(os.path.normpath, os_sandbox._config_places([(str(config), str(chat.folder))], [str(chat.folder)]))
    )
    assert [key for key in PROGRAM_KEYS if str(chat.folder / key) not in places] == []


def _closed(chat: Chat, *values: tuple[str, str]) -> set[str]:
    """Return the places that a git config closes, by their names in the chat's folder.

    Args:
        chat: The chat.
        values: Each key with its value.
    """
    config = chat.root / "config"
    config.write_text("")
    for key, value in values:
        subprocess.run(["/usr/bin/git", "config", "--file", str(config), "--add", key, value], check=True, cwd="/")
    roots = [str(chat.folder)]
    places = os_sandbox._every_path(os_sandbox._config_places([(str(config), roots[0])], roots), roots, True)
    return {os.path.relpath(place, roots[0]) for place in places}


@on_mac
def test_the_table_has_only_keys_that_git_documents() -> None:
    """Check the spelling of each key against git's own list, because a wrong one gives no protection."""
    text = subprocess.run(["/usr/bin/git", "help", "--config"], check=True, capture_output=True, text=True).stdout
    keys = {f"{line.partition('.')[0]}.{line.rpartition('.')[2]}".lower() for line in text.split()}
    sections = {f"{key.partition('.')[0]}.*" for key in keys}
    ours = {key for key, kind in os_sandbox._GIT_KEYS.items() if kind != "branch"}
    assert sorted(ours - keys - sections) == KEYS_OF_OTHER_PAGES
    # A key of git that is not in the table must not count as one of another tool.
    # The last line of the list is a hint, and hasconfig is a condition of includeIf.
    ours = {line.partition(".")[0].lower() for line in text.splitlines()[:-1] if line and ":" not in line}
    assert ours <= os_sandbox._GIT_SECTIONS


# Keys that git's list does not have, from gitattributes(5), git-svn(1), git-send-email(1), git-archive(1) and the pages
# of git gui, git maintenance and scalar.
KEYS_OF_OTHER_PAGES = """
    extensions.compatobjectformat extensions.noop extensions.noop-v1 extensions.objectformat extensions.partialclone
    extensions.preciousobjects extensions.relativeworktrees extensions.submodulepathconfig extensions.worktreeconfig
    filter.process gui.recentrepo maintenance.repo scalar.repo sendemail.sendmailcmd svn.authorsprog tar.command
""".split()  # noqa: SIM905


# Each key whose value is only data. A new one needs a reason from the documentation: its value names no program, no
# repository, and no path but one that git reads or writes as data.
DATA_KEYS = """
    add.ignoreerrors am.keepcr am.messageid am.threeway apply.ignorewhitespace apply.whitespace attr.tree
    bitmappseudomerge.decay bitmappseudomerge.maxmerges bitmappseudomerge.pattern bitmappseudomerge.samplerate
    bitmappseudomerge.stablesize bitmappseudomerge.stablethreshold bitmappseudomerge.threshold blame.blankboundary
    blame.coloring blame.date blame.ignorerevsfile blame.markignoredlines blame.markunblamablelines blame.showemail
    blame.showroot branch.autosetupmerge branch.autosetuprebase branch.description branch.gh-merge-base
    branch.merge branch.rebase branch.sort branch.vscode-merge-base bundle.heuristic
    bundle.mode bundle.version checkout.defaultremote checkout.guess checkout.thresholdforparallelism checkout.workers
    clean.requireforce clone.defaultremotename clone.filtersubmodules clone.rejectshallow commit.cleanup commit.gpgsign
    commit.status commit.template commit.verbose commitgraph.changedpaths commitgraph.changedpathsversion
    commitgraph.generationversion commitgraph.maxnewfilters commitgraph.readchangedpaths completion.commands core.abbrev
    core.alternaterefsprefixes core.autocrlf core.bare core.bigfilethreshold core.checkroundtripencoding core.checkstat
    core.commentchar core.commentstring core.commitgraph core.compression core.createobject core.deltabasecachelimit
    core.eol core.excludesfile core.filemode core.filesreflocktimeout core.fsmonitorhookversion core.fsync
    core.fsyncmethod core.fsyncobjectfiles core.hidedotfiles core.ignorecase core.ignorestat core.lockfilepid
    core.logallrefupdates core.loosecompression core.maxtreedepth core.multipackindex core.notesref core.packedgitlimit
    core.packedgitwindowsize core.packedrefstimeout core.precomposeunicode core.prefersymlinkrefs core.preloadindex
    core.protecthfs core.protectntfs core.quotepath core.repositoryformatversion core.safecrlf core.sharedrepository
    core.sparsecheckout core.sparsecheckoutcone core.splitindex core.symlinks core.trustctime core.unsetenvvars
    core.untrackedcache core.usereplacerefs core.warnambiguousrefs core.whitespace credential.interactive
    credential.protectprotocol credential.sanitizeprompt credential.usehttppath credential.username
    credentialcache.ignoresighup credentialstore.locktimeoutms diff.algorithm diff.autorefreshindex diff.binary
    diff.cachetextconv diff.colormoved diff.colormovedws diff.context diff.dirstat diff.dstprefix diff.ignoresubmodules
    diff.indentheuristic diff.interhunkcontext diff.mnemonicprefix diff.noprefix diff.relative diff.renamelimit
    diff.renames diff.srcprefix diff.statgraphwidth diff.statnamewidth diff.submodule diff.suppressblankempty
    diff.trustexitcode diff.wordregex diff.wserrorhighlight diff.xfuncname difftool.guidefault difftool.prompt
    difftool.trustexitcode extensions.compatobjectformat extensions.noop extensions.noop-v1 extensions.objectformat
    extensions.preciousobjects extensions.relativeworktrees extensions.submodulepathconfig extensions.worktreeconfig
    fastimport.unpacklimit feature.experimental feature.manyfiles fetch.all fetch.bundlecreationtoken fetch.fsckobjects
    fetch.negotiationalgorithm fetch.output fetch.parallel fetch.prune fetch.prunetags fetch.recursesubmodules
    fetch.showforcedupdates fetch.unpacklimit fetch.writecommitgraph format.attach format.cc format.commitlistformat
    format.coverfromdescription format.coverletter format.encodeemailheaders format.filenamemaxlength
    format.forceinbodyfrom format.from format.headers format.mboxrd format.noprefix format.notes format.numbered
    format.outputdirectory format.pretty format.signature format.signoff format.subjectprefix format.suffix
    format.thread format.to format.useautobase fsmonitor.allowremote gc.aggressivedepth gc.aggressivewindow gc.auto
    gc.autodetach gc.autopacklimit gc.bigpackthreshold gc.cruftpacks gc.logexpiry gc.maxcruftsize gc.packrefs
    gc.pruneexpire gc.reflogexpire gc.reflogexpireunreachable gc.repackfilter gc.rerereresolved gc.rerereunresolved
    gc.worktreepruneexpire gc.writecommitgraph gitcvs.allbinary gitcvs.commitmsgannotation gitcvs.dbpass
    gitcvs.dbtablenameprefix gitcvs.dbuser gitcvs.enabled gitcvs.usecrlfattr gitflow.bugfix gitflow.develop
    gitflow.feature gitflow.hotfix gitflow.master gitflow.release gitflow.support gitflow.versiontag gitweb.avatar
    gitweb.blame gitweb.category gitweb.description gitweb.grep gitweb.highlight gitweb.owner gitweb.patches
    gitweb.pickaxe gitweb.showsizes gitweb.snapshot gpg.format gpg.mintrustlevel grep.column
    grep.extendedregexp grep.fallbacktonoindex grep.fullname grep.linenumber grep.patterntype grep.threads
    gui.blamehistoryctx gui.commitmsgwidth gui.copyblamethreshold gui.diffcontext gui.displayuntracked gui.encoding
    gui.fastcopyblame gui.gcwarning gui.matchtrackingbranch gui.newbranchtemplate gui.pruneduringfetch gui.recentrepo
    gui.trustmtime guitool.argprompt guitool.confirm guitool.needsfile guitool.noconsole guitool.norescan guitool.prompt
    guitool.revprompt guitool.revunmerged guitool.title help.autocorrect help.format hook.enabled hook.event
    http.curloptresolve http.delegation http.emptyauth http.extraheader http.followredirects http.keepalivecount
    http.keepaliveidle http.keepaliveinterval http.lowspeedlimit http.lowspeedtime http.maxrequests http.maxretries
    http.maxretrytime http.minsessions http.noepsv http.postbuffer http.proactiveauth http.proxy http.proxyauthmethod
    http.proxysslcertpasswordprotected http.retryafter http.savecookies http.schannelcheckrevoke
    http.schannelusesslcainfo http.sslbackend http.sslcertpasswordprotected http.sslcerttype http.sslcipherlist
    http.sslkeytype http.ssltry http.sslverify http.sslversion http.useragent http.version imap.authmethod imap.folder
    imap.host imap.pass imap.port imap.preformattedhtml imap.sslverify imap.user index.recordendofindexentries
    index.recordoffsettable index.skiphash index.sparse index.threads index.version init.defaultbranch
    init.defaultobjectformat init.defaultrefformat init.defaultsubmodulepathconfig instaweb.local instaweb.port
    interactive.singlekey log.abbrevcommit log.date log.decorate log.diffmerges log.excludedecoration log.follow
    log.graphcolors log.initialdecorationset log.mailmap log.showroot log.showsignature lsrefs.unborn mailinfo.scissors
    mailmap.blob mailmap.file maintenance.auto maintenance.autodetach maintenance.batchsize maintenance.enabled
    maintenance.schedule maintenance.splitfactor maintenance.strategy merge.autostash merge.branchdesc
    merge.conflictstyle merge.defaulttoupstream merge.directoryrenames merge.ff merge.log merge.name merge.recursive
    merge.renamelimit merge.renames merge.renormalize merge.stat merge.suppressdest merge.verbosity
    merge.verifysignatures mergetool.guidefault mergetool.hasoutput mergetool.hideresolved mergetool.keepbackup
    mergetool.keeptemporaries mergetool.prompt mergetool.trustexitcode mergetool.useautomerge mergetool.writetotemp
    pack.allowpackreuse pack.compression pack.deltacachelimit pack.deltacachesize pack.depth pack.indexversion
    pack.island pack.islandcore pack.packsizelimit pack.preferbitmaptips pack.readreverseindex pack.threads
    pack.usebitmapboundarytraversal pack.usebitmaps pack.usepathwalk pack.usesparse pack.window pack.windowmemory
    pack.writebitmaphashcache pack.writebitmaplookuptable pack.writereverseindex promisor.acceptfromserver
    promisor.advertise promisor.checkfields promisor.quiet promisor.sendfields promisor.storefields protocol.allow
    protocol.version pull.autostash pull.ff pull.rebase push.autosetupremote push.default push.followtags push.gpgsign
    push.negotiate push.pushoption push.recursesubmodules push.usebitmaps push.useforceifincludes
    rebase.abbreviatecommands rebase.autosquash rebase.autostash rebase.backend rebase.forkpoint
    rebase.instructionformat rebase.maxlabellength rebase.missingcommitscheck rebase.rebasemerges
    rebase.reschedulefailedexec rebase.stat rebase.updaterefs receive.advertiseatomic receive.advertisepushoptions
    receive.autogc receive.certnonceseed receive.certnonceslop receive.denycurrentbranch receive.denydeletecurrent
    receive.denydeletes receive.denynonfastforwards receive.fsckobjects receive.hiderefs receive.keepalive
    receive.maxinputsize receive.procreceiverefs receive.shallowupdate receive.unpacklimit receive.updateserverinfo
    reftable.blocksize reftable.geometricfactor reftable.indexobjects reftable.locktimeout reftable.restartinterval
    remote.fetch remote.followremotehead remote.gh-resolved remote.mirror remote.partialclonefilter remote.promisor
    remote.proxy remote.proxyauthmethod remote.prune remote.prunetags remote.push remote.serveroption
    remote.skipdefaultupdate remote.skipfetchall remote.tagopt repack.cruftdepth repack.cruftthreads repack.cruftwindow
    repack.cruftwindowmemory repack.midxmustcontaincruft repack.packkeptobjects repack.updateserverinfo
    repack.usedeltabaseoffset repack.usedeltaislands repack.writebitmaps replay.refaction rerere.autoupdate
    rerere.enabled revert.reference safe.barerepository safe.directory sendemail.aliasfiletype sendemail.annotate
    sendemail.bcc sendemail.blob sendemail.cc sendemail.chainreplyto sendemail.confirm sendemail.envelopesender
    sendemail.forbidsendmailvariables sendemail.from sendemail.identity sendemail.imapsentfolder sendemail.mailmap
    sendemail.multiedit sendemail.outlookidfix sendemail.signedoffbycc sendemail.smtpbatchsize sendemail.smtpdomain
    sendemail.smtpencryption sendemail.smtppass sendemail.smtprelogindelay sendemail.smtpserverport sendemail.smtpuser
    sendemail.suppresscc sendemail.suppressfrom sendemail.thread sendemail.to sendemail.transferencoding
    sendemail.useimaponly sendemail.validate sendemail.xmailer showbranch.default sparse.expectfilesoutsideofpatterns
    splitindex.maxpercentchange splitindex.sharedindexexpire ssh.variant stash.index stash.showincludeuntracked
    stash.showpatch stash.showstat status.aheadbehind status.branch status.comparebranches status.displaycommentprefix
    status.relativepaths status.renamelimit status.renames status.short status.showstash status.showuntrackedfiles
    status.submodulesummary submodule.active submodule.alternateerrorstrategy submodule.alternatelocation
    submodule.branch submodule.fetchjobs submodule.fetchrecursesubmodules submodule.ignore submodule.propagatebranches
    submodule.recurse tag.forcesignannotated tag.gpgsign tag.sort tar.umask trace2.configparams trace2.destinationdebug
    trace2.envvars trace2.eventbrief trace2.eventnesting trace2.maxfiles trace2.normalbrief trace2.perfbrief
    trailer.ifexists trailer.ifmissing trailer.key trailer.separators trailer.where transfer.advertiseobjectinfo
    transfer.advertisesid transfer.bundleuri transfer.credentialsinurl transfer.fsckobjects transfer.hiderefs
    transfer.unpacklimit uploadarchive.allowunreachable uploadpack.allowanysha1inwant uploadpack.allowfilter
    uploadpack.allowreachablesha1inwant uploadpack.allowrefinwant uploadpack.allowtipsha1inwant uploadpack.hiderefs
    uploadpack.keepalive uploadpackfilter.allow uploadpackfilter.maxdepth user.email user.name user.useconfigonly
    versionsort.suffix worktree.guessremote worktree.userelativepaths
    advice.pushFetchFirst author.name color.diff.old column.ui committer.name fsck.badTimezone
    fetch.fsck.badTimezone receive.fsck.badTimezone i18n.commitEncoding notes.rewrite.amend pretty.x
""".split()  # noqa: SIM905
# Each other key of git that starts no program and names no repository. Its value can be a path or a program's name.
PATH_KEYS = """
    branch.x.mergeOptions bundle.x.uri core.attributesFile diff.orderFile extensions.refStorage
    fetch.bundleURI fetch.fsck.skipList format.signatureFile fsck.skipList fsmonitor.socketDir gc.repackFilterTo
    gitcvs.dbDriver gitcvs.dbName gitcvs.logFile gitweb.url gpg.ssh.allowedSignersFile gpg.ssh.revocationFile
    gui.spellingDictionary help.htmlPath http.cookieFile http.pinnedPubkey http.proxySSLCAInfo http.proxySSLCert
    http.proxySSLKey http.sslCAInfo http.sslCAPath http.sslCert http.sslKey http.https://h.c/x.y.sslKey
    mergetool.vimdiff.layout pull.octopus pull.twohead receive.fsck.skipList sendemail.aliasesFile
    sendemail.mailmap.file sendemail.smtpSSLCertPath sendemail.smtpSSLClientCert sendemail.smtpSSLClientKey
    sendemail.smtpServerOption trace2.eventTarget trace2.normalTarget trace2.perfTarget user.signingKey
    gitflow.path.hooks svn.configdir
""".split()  # noqa: SIM905


@on_mac
@pytest.mark.parametrize("start", ["", "./"])
def test_only_a_key_that_holds_data_leaves_its_folder_open(chat: Chat, start: str) -> None:
    """Check each key with the name of a folder that is there, as a plain word and as a path."""
    lines = []
    for number, key in enumerate([*DATA_KEYS, *PATH_KEYS]):
        (chat.folder / f"d{number}").mkdir()
        section, rest = key.split(".", 1)
        middle, _, name = rest.rpartition(".")
        lines.append(f'[{section} "{middle}"]' if middle else f"[{section}]")
        lines.append(f"\t{name} = {start}d{number}")
    config = chat.root / "config"
    config.write_text("\n".join(lines) + "\n")
    places = os_sandbox._config_places([(str(config), str(chat.folder))], [str(chat.folder)])
    closed = set(map(os.path.normpath, places))
    is_closed = {key: f"{chat.folder}/d{number}" in closed for number, key in enumerate([*DATA_KEYS, *PATH_KEYS])}
    assert [key for key in DATA_KEYS if is_closed[key]] == []
    assert [key for key in PATH_KEYS if not is_closed[key]] == []


@on_mac
def test_each_data_key_is_in_the_test_of_the_table() -> None:
    """Check that nobody can call a key data in the code alone."""
    data = {key for key, kind in os_sandbox._GIT_KEYS.items() if kind == "data"}
    sections = {key.removesuffix(".*") for key in data if key.endswith(".*")}
    assert data <= {*DATA_KEYS, *(f"{section}.*" for section in sections)}
    assert sections <= {key.partition(".")[0] for key in DATA_KEYS}


# From the manuals of git, AWS CodeCommit, GitHub CLI, Homebrew and the usual tools.
USUAL_COMMANDS = [
    ("credential.helper", '!f() { test "$1" = get && echo "password=$(cat $HOME/.secret)"; }; f'),
    ("credential.helper", "!aws codecommit credential-helper $@"),
    ("credential.helper", "!AWS_PROFILE=dev aws codecommit credential-helper $@"),
    ("credential.helper", "!f() { echo username=api; echo password=$TOKEN; }; f"),
    ("credential.helper", '!f() { echo "username=${GIT_USER:-api}"; echo "password=$(op read x)"; }; f'),
    ("credential.helper", '!f() { if [ "$1" = get ]; then vault kv get -field=token x; fi; }; f'),
    ("credential.helper", "!$(brew --prefix)/bin/gh auth git-credential"),
    ("credential.helper", '!"$(command -v gh)" auth git-credential'),
    ("credential.helper", '!f() { PATH="/opt/homebrew/bin:$PATH"; export PATH; gh auth git-credential "$1"; }; f'),
    ("trailer.sign.command", 'echo "$(git config user.name) <$(git config user.email)>"'),
    ("trailer.sign.cmd", 'echo "$(git config user.name) <$(git config user.email)>"'),
    ("trailer.help.cmd", 'test -n "$1" && git log --author="$1" -1 --format="%aN <%aE>" || true'),
    ("trailer.count.cmd", "git shortlog -s --author=\"$1\" HEAD | awk '{print $1}'"),
    ("diff.docx.textconv", "sh -c 'pandoc --to=markdown \"$0\"'"),
    ("diff.x.textconv", "sh -c 'jq . \"$1\"' --"),
    ("diff.x.textconv", """awk '{$1=""; print} $2 == "test" {print $2/$3}'"""),
    ("filter.x.clean", "sed -e 's/password=.*/password=token/'"),
    ("filter.x.clean", 'openssl enc -S store -k "$(cat ~/.key)"'),
    ("merge.x.driver", 'sh -c \'git merge-file --union "$1" "$2" "$3"\' -- %A %O %B'),
    ("mergetool.x.cmd", 'code --wait "$(cd $(dirname "$LOCAL") && pwd)/$(basename "$LOCAL")"'),
    ("core.pager", "less -x$(tput cols)"),
    ("core.pager", "LESSCHARSET=utf-8 less"),
    ("core.editor", "${EDITOR:-code} --wait"),
    ("core.editor", "sh -c 'open -W \"$1\"' --"),
]


@on_mac
@pytest.mark.parametrize(("key", "value"), USUAL_COMMANDS)
def test_a_word_of_a_usual_command_closes_no_folder(chat: Chat, key: str, value: str) -> None:
    """Check that the folders of a project stay open when a git config has a command with ``$1`` or ``$(...)``."""
    names = {*re.findall(r"[a-z][\w-]+", value)}
    for name in names:
        (chat.folder / name).mkdir()
    assert not names & _closed(chat, (key, value))


@on_mac
@pytest.mark.parametrize("value", [value for key, value in USUAL_COMMANDS if key == "credential.helper"][:2])
def test_git_changes_a_folder_with_the_name_of_a_word(chat: Chat, value: str) -> None:
    """Check normal git work, in the real sandbox, in folders with the names of the words of a credential helper."""
    folders = "aws test"
    setup = f"{START}; for d in {folders}; do mkdir $d; echo a > $d/a; done; git add .; git commit -qm b; git branch b"
    chat.run(setup, unsandboxed=True)
    subprocess.run(["/usr/bin/git", "config", "credential.helper", value], cwd=chat.folder, check=True)
    chat.run(
        f"for d in {folders}; do echo b > $d/a; echo b > $d/b; done; git add . && git commit -qm c && git switch -q b && "
        f"git merge -q main && for d in {folders}; do echo c > $d/a; done; git stash -q && git stash pop -q && touch done"
    )
    assert (chat.folder / "done").exists()
    assert [(chat.folder / name).read_text() for name in ("aws/a", "aws/b", "test/a", "test/b")] == ["c\n", "b\n"] * 2


@on_mac
@pytest.mark.parametrize(
    ("key", "value", "folder"),
    [
        ("gitflow.prefix.feature", "feature/", "feature"),
        ("gitflow.branch.develop", "develop", "develop"),
        ("remote.origin.gh-resolved", "base", "base"),
        ("branch.main.gh-merge-base", "docs", "docs"),
        ("branch.main.vscode-merge-base", "origin/main", "origin/main"),
        ("help.format", "web", "web"),
        ("protocol.file.allow", "user", "user"),
        ("push.recurseSubmodules", "check", "check"),
        ("gui.encoding", "utf-8", "utf-8"),
        ("fetch.fsck.badTimezone", "ignore", "ignore"),
        ("gitflow.origin", "origin", "origin"),
        ("gitflow.multi-hotfix", "true", "true"),
        ("gitflow.branch.develop.base", "main", "main"),
        ("gitflow.branch.develop.parent", "release/a", "release/a"),
        ("gitflow.branch.feature.prefix", "feature/", "feature"),
        ("gitflow.branch.feature.type", "topic", "topic"),
        ("git-town.main-branch", "main", "main"),
        ("git-town-branch.x.parent", "feature/a", "feature/a"),
        ("remote.origin.glab-resolved", "base", "base"),
        ("branch.main.github-pr-owner-number", "a#docs#1", "a#docs#1"),
        ("lfs.storage", "data", "data"),
        ("delta.features", "decorations", "decorations"),
    ],
)
def test_a_word_in_a_setting_of_a_common_tool_closes_no_folder(chat: Chat, key: str, value: str, folder: str) -> None:
    """Check what git-flow, VS Code, GitHub CLI and git itself write."""
    (chat.folder / folder).mkdir(parents=True)
    assert _closed(chat, (key, value)) == set()


@on_mac
@pytest.mark.parametrize(
    ("key", "stops"),
    [("safe.directory", False), ("gui.recentRepo", False), ("maintenance.repo", True), ("remote.o.url", True)],
)
def test_only_a_repository_that_git_enters_must_be_readable(chat: Chat, key: str, stops: bool) -> None:
    """Check a permission and a history list against the keys whose repositories git uses by itself."""
    shut = chat.root / "shut"
    shut.mkdir()
    shut.chmod(0)
    try:
        with pytest.raises(OSError, match="cannot be read") if stops else contextlib.nullcontext():
            assert _closed(chat, (key, f"{shut}/r")) == set()
    finally:
        shut.chmod(0o700)


# Each key that names a repository.
REPOSITORY_KEYS = """
    branch.a/b.c.remote branch.x.pushRemote extensions.partialClone maintenance.repo remote.O/a.b.PushURL
    remote.o.url remote.pushDefault remotes.x scalar.repo submodule.a/b.url submodule.x.gitdir
""".split()  # noqa: SIM905


@on_mac
@pytest.mark.parametrize("key", REPOSITORY_KEYS)
def test_a_repository_key_closes_what_git_reads_as_control(chat: Chat, key: str) -> None:
    """Check a missing repository, a normal folder, a part of a repository, and one behind a file."""
    closed = _closed(chat, (key, f"{chat.folder}/up"))
    assert {"up/HEAD", "up.git/HEAD"} <= closed
    assert not {"up", "up/config", "up/hooks"} & closed
    (chat.folder / "up/HEAD").mkdir(parents=True)
    closed = _closed(chat, (key, f"{chat.folder}/up"))
    assert "up/HEAD/.git" in closed
    assert not {"up", "up/HEAD", "up/config"} & closed
    (chat.folder / "up/HEAD").rmdir()
    (chat.folder / "up/HEAD").symlink_to("refs/heads/main")
    names = {"up/HEAD", "up/config", "up/config.worktree", "up/hooks", "up/info", "up/commondir"}
    assert names <= _closed(chat, (key, f"{chat.folder}/up"))
    (chat.folder / "file").write_text("gitdir: real")
    assert {"file", "real/HEAD"} <= _closed(chat, (key, f"{chat.folder}/file"))
    (chat.folder / "link").symlink_to("real")
    assert {"link", "real/HEAD"} <= _closed(chat, (key, f"{chat.folder}/link/"))
    (chat.folder / "work/.git").mkdir(parents=True)
    (chat.folder / "work/.git/HEAD").touch()
    assert "work/.git/HEAD" not in _closed(chat, (key, f"{chat.folder}/work"))


@on_mac
@pytest.mark.parametrize(
    ("value", "place"),
    [
        ("up", "up/HEAD"),
        ("./up/", "up.git/HEAD"),
        ("../project/a:b", "a:b/HEAD"),
        ("file://{folder}/my%20up", "my up/HEAD"),
        ("file://localhost{folder}/up", "up/HEAD"),
        ("ssh://me@localhost:22{folder}/up", "up/HEAD"),
        ("ssh://localhost/~/../project/up", "up/HEAD"),
        ("localhost:{folder}/up", "up/HEAD"),
        ("me@localhost:~/../project/up", "up/HEAD"),
        ("localhost:../project/up", "up/HEAD"),
        ("ext::./x.sh %S", "x.sh"),
        ("EXT::sh later", "later"),
        ("a::ext::./x.sh", "x.sh"),
        ("ext::x ./tools", "tools"),
    ],
)
def test_each_form_of_a_url_closes_its_place(chat: Chat, value: str, place: str) -> None:
    """Check paths, URLs of this Mac, and the URLs that git gives to a program."""
    (chat.folder / "tools").mkdir()
    value = value.format(folder=chat.folder)
    assert place in _closed(chat, ("remote.o.url", value))
    assert place in _closed(chat, (f"url.{value}.insteadOf", "gh:"))


@on_mac
def test_what_other_keys_say_about_a_url_counts(chat: Chat) -> None:
    """Check a rewrite, a program for the URL, and the name of a remote in place of a path."""
    rewrite = (f"url.{chat.folder}/srv/.insteadOf", "gh:")
    assert "srv/a/HEAD" in _closed(chat, ("remote.o.url", "gh:a"), rewrite)
    assert "x.sh" in _closed(chat, ("remote.o.url", "./x.sh %S"), ("remote.o.vcs", "ext"))
    url = ("remote.up.url", "https://host.com/up")
    assert _closed(chat, url, ("branch.main.remote", "up"), ("remote.pushDefault", "up")) == set()
    assert "up/HEAD" in _closed(chat, ("branch.main.remote", "up"))
    assert "up/HEAD" in _closed(chat, url, ("remote.o.url", "up"))
    assert "b/HEAD" in _closed(chat, ("remotes.all", "a b"))
    # maintenance.repo is always a path, never a remote or a URL.
    assert "up/HEAD" in _closed(chat, url, ("maintenance.repo", "up"))
    assert "a::b/HEAD" in _closed(chat, ("maintenance.repo", "a::b"))


@on_mac
def test_a_remote_that_git_may_not_see_is_no_name(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check remotes behind an include, behind a condition, and in the settings of the user and the environment."""
    use = ("branch.main.remote", "up")
    inner, outer = chat.root / "inner", chat.root / "outer"
    _set_config(inner, "remote.up.url", "https://h.c/a")
    _set_config(outer, "include.path", str(inner))
    assert _closed(chat, use, ("include.path", str(outer))) == set()
    for file in (inner, outer):
        assert "up/HEAD" in _closed(chat, use, ("includeIf.onbranch:other.path", str(file)))
    subprocess.run(["/usr/bin/git", "init", "-q", str(chat.folder)], check=True, cwd="/")
    _set_config(chat.folder / ".git/config", *use)
    places = [{"GIT_CONFIG_GLOBAL": str(file)} for file in (inner, outer)]
    for env in (*places, {"GIT_CONFIG_KEY_0": "remote.up.url", "GIT_CONFIG_VALUE_0": "https://h.c/a"}):
        with monkeypatch.context() as patch:
            for name, value in env.items():
                patch.setenv(name, value)
            assert f"{chat.folder}/up/HEAD" in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]
    # git reads this file only for one worktree, and only with extensions.worktreeConfig.
    for text in ('[remote "up"]\n\turl = https://h.c/a\n', f"[include]\n\tpath = {inner}\n"):
        (chat.folder / ".git/config.worktree").write_text(text)
        assert f"{chat.folder}/up/HEAD" in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]


@on_mac
@pytest.mark.parametrize("place", ["global", "condition", "worktree"])
@pytest.mark.parametrize("moved", [["vcs"], ["vcs", "url"]])
def test_a_helper_that_git_may_not_see_closes_both(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, place: str, moved: list[str]
) -> None:
    """Check a URL that is a program with ``remote.<name>.vcs`` and a repository without it."""
    subprocess.run(["/usr/bin/git", "init", "-q", str(chat.folder)], check=True, cwd="/")
    own, other = chat.folder / ".git/config", chat.root / "other"
    if place == "worktree":
        other = chat.folder / ".git/config.worktree"
        _set_config(own, "extensions.worktreeConfig", "true")
    elif place == "condition":
        _set_config(own, "includeIf.onbranch:main.path", str(other))
    else:
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(other))
    for name, value in {"vcs": "ext", "url": "./up"}.items():
        _set_config(other if name in moved else own, f"remote.o.{name}", value)
    closed = os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]
    assert {f"{chat.folder}/up", f"{chat.folder}/up/HEAD"} <= {*closed}


@on_mac
def test_a_remote_with_no_usable_url_is_no_name(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check an empty URL, which removes those before it, and a name that git refuses."""
    use, url, empty = ("branch.main.remote", "up"), ("remote.up.url", "https://h.c/a"), ("remote.up.url", "")
    for values in ([empty], [url, empty], [empty, url]):
        assert "up/HEAD" in _closed(chat, use, *values)
    path = f"{chat.folder}/up"
    assert "up/HEAD" in _closed(chat, ("branch.main.remote", path), (f"remote.{path}.url", "https://h.c/a"))
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote.up.url")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "")
    subprocess.run(["/usr/bin/git", "init", "-q", str(chat.folder)], check=True, cwd="/")
    for key, value in (use, url):
        _set_config(chat.folder / ".git/config", key, value)
    assert f"{chat.folder}/up/HEAD" in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]


@on_mac
@pytest.mark.parametrize("key", ["core.sshCommand", "a.newKey"])
@pytest.mark.parametrize(
    ("value", "folders"),
    [
        ("PATH=./tools/bin:$PATH prog", {"tools/bin"}),
        ("PATH={folder}/tools/bin:$PATH prog", {"tools/bin"}),
        ("PATH=/usr/bin:tools/bin:bin prog", {"tools/bin", "bin"}),
        ("PATH=bin prog", {"bin"}),
        ('PATH="bin:$PATH" prog', {"bin"}),
        ("env PYTHONPATH='bin:tools/bin' prog", {"tools/bin", "bin"}),
        ("prog --dirs a:tools/bin", {"tools/bin"}),
        ("PATH=./tools/bin${PATH:+:$PATH} prog", {"tools/bin"}),
        ('PATH="./tools/bin${PATH:+:$PATH}" prog', {"tools/bin"}),
        ("PATH=$PWD/tools/bin${PATH:+:$PATH} prog", {"tools/bin"}),
        ('PATH="$(git rev-parse --show-toplevel)/tools/bin${PATH:+:$PATH}" prog', {"tools/bin"}),
        ("PATH=`pwd`/tools/bin${PATH+:$PATH} prog", {"tools/bin"}),
        ("PATH=$(cd $(dirname $PWD/x); pwd)/tools/bin prog", {"tools/bin"}),
        ("PATH=bin${PATH:+:$PATH} prog", {"bin"}),
        ("PATH=${PATH:+$PATH:}bin prog", {"bin"}),
        ('PATH=${PATH:+"$PATH:"}./tools/bin prog', {"tools/bin"}),
        ("PATH=${PATH:+${X:+$X:}./tools/bin:}bin prog", {"tools/bin", "bin"}),
        ("PATH=${X:-./tools/bin}:$PATH prog", {"tools/bin"}),
        ("PATH=${X-bin}:$PATH prog", {"bin"}),
        ("PATH=${X:-$PWD/tools/bin}:$PATH prog", {"tools/bin"}),
        ("PATH=${X:-.}/tools/bin prog", {"tools/bin"}),
        ("PATH=./tools$X/bin prog", {"tools/bin"}),
        ("PATH=${PWD%/}/tools/bin${PATH:+:$PATH} prog", {"tools/bin"}),
        ("PATH+=:bin prog", {"bin"}),
        ("sh -c 'PATH=bin${PATH:+:$PATH}; prog'", {"bin"}),
        ("D=bin; PATH=$D:$PATH prog", {"bin"}),
        ("D=./tools; $D/bin/prog", {"tools"}),
        ("for d in bin; do $d/prog; done", {"bin"}),
        ("read d <<< bin; $d/prog", {"bin"}),
        ("set -- bin; PATH=$1:$PATH prog", {"bin"}),
        ("PATH=$(echo bin):$PATH prog", {"bin"}),
        ("./{bin,x}/prog", {"bin"}),
        ("PATH=~+/tools/bin:$PATH prog", {"tools/bin"}),
        ("${X:-bin}/prog", {"bin"}),
        ("PATH=./my\\ tools${PATH:+:$PATH} prog", {"my tools"}),
        ("PATH='my tools'${PATH:+:$PATH} prog", {"my tools"}),
        ("PATH=bin:$PATH prog # it's here", {"bin"}),
        ("PYTHONPATH=./tools${PYTHONPATH:+:$PYTHONPATH} python3 -c 'import x'", {"tools"}),
        ("f() { PATH=$1:$PATH prog; }; f bin", {"bin"}),
        ("sh -c 'PATH=\"$0:$PATH\"; prog' bin", {"bin"}),
        ("f() { $1/prog; }; f bin", {"bin"}),
        ("printf -v d bin; ./$d/prog", {"bin"}),
        ('D=bin; test -x x && exec "$D"/prog', {"bin"}),
        ("D=bin; node $D", {"bin"}),
        ("node ${X:-bin}", {"bin"}),
        ("sh -c '\"$1\"' x bin", {"bin"}),
        ("$(printf %s/prog bin)", {"bin"}),
        ("D=bin; PATH=/usr/bin:$(cd $D && pwd) prog", {"bin"}),
        ("PERL5LIB=bin prog", {"bin"}),
        ("awk '{print $1}'; D=bin; $D/prog", {"bin"}),
        ("sed 's/a/b/' x; `echo bin`/prog", {"bin"}),
        # A list with a space, and each way to write it.
        ('D=bin; export PATH="$HOME/My Apps/x:$D:$PATH"; prog', {"bin"}),
        ("D=bin; PATH=/a\\ b/x:$D:$PATH prog", {"bin"}),
        ('PATH="/a b/x:$(echo bin):$PATH" prog', {"bin"}),
        ('f() { PATH="/a b/x:$1:$PATH" prog; }; f bin', {"bin"}),
        ("sh -c 'PATH=\"/a b/x:$0:$PATH\"; prog' bin", {"bin"}),
        ('D=bin; PERL5LIB="/a b:$D" perl -MZed -e1', {"bin"}),
        # A program that starts or enters a folder.
        ("D=bin; python3 -W ignore $D", {"bin"}),
        ("D=bin; node --title x $D", {"bin"}),
        ('D=bin; "/usr/bin/python3" $D', {"bin"}),
        ('D=bin; "node" "$D"', {"bin"}),
        ("D=bin; PYTHONHOME=$D python3 -c 1", {"bin"}),
        ("D=bin; cd $D && ./prog", {"bin"}),
        ("D=bin; perl -I $D -MZed -e1", {"bin"}),
        ("D=bin; make -C $D", {"bin"}),
        ("f() { cd $1; ./prog; }; f bin", {"bin"}),
        ("f() { $1/prog; }; f bin; { :; }; f", {"bin"}),
        ("set -- bin; cd $1; ./prog", {"bin"}),
        ("cd $(echo bin) && ./prog", {"bin"}),
        ("cd ${X:-bin} && ./prog", {"bin"}),
        ("$(command -v node) bin", {"bin"}),
        ('"${PYTHON:-python3}" bin', {"bin"}),
        # The program reads the variable itself.
        ("D=bin node -e 'require(\"./\"+process.env.D)'", {"bin"}),
        ("BINARIES=bin prog", {"bin"}),
        ("awk -v d=bin 'BEGIN{system(d \"/prog\")}'", {"bin"}),
        ("echo bin | awk '{system($1 \"/prog\")}'", {"bin"}),
        ('echo bin | awk \'{print $1 "/prog" | "sh"}\'', {"bin"}),
        # An option -e of a program that is not sed, and a text that only starts as one for sed.
        ("perl -e 's/a/b/; system \"./bin/prog\"'", {"bin/prog"}),
        ("sed 's/a/b/;' x; D=bin; $D/prog", {"bin"}),
        # A shell gets the text.
        ("f() { printf %s/prog $1 | sh; }; f bin", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | sh", {"bin"}),
        # A command that prints its own words.
        ("$(git log -1 --format=bin)/prog", {"bin"}),
        ("$(git config --default bin a.b)/prog", {"bin"}),
        ("$(cat <<< bin)/prog", {"bin"}),
        ("echo bin | { read d; $d/prog; }", {"bin"}),
        ("D=.; D=bin; $D/prog", {"bin"}),
        # Programs that read, but not with these words.
        ("for d in bin; do op run -- python3 $d; done", {"bin"}),
        ("for d in bin; do openssl enc -provider-path $d; done", {"bin"}),
        ("GIT_X=bin git log", {"bin"}),
        ("prog -o plugins=bin", {"bin"}),
        # A command inside a command, and a default with an unknown start.
        ("echo `$(printf bin)/prog`", {"bin"}),
        ("echo `$(cd bin && pwd)/prog`", {"bin"}),
        ("echo `{bin,no}/prog`", {"bin"}),
        ("echo $(`printf bin`/prog)", {"bin"}),
        ("cat {$($(printf bin)/prog),x}", {"bin"}),
        ('f() { "${E:-"$1"/prog}" a; }; f bin', {"bin"}),
        ("sh -c '\"${E:-$0/prog}\" a' bin", {"bin"}),
        ("${E:-${D:-bin}/prog}", {"bin"}),
        # A pipe gives the words to anything but a program that only reads.
        ("echo bin | sed 's,$,/prog,' | (sh)", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | { sh; }", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | { cat; sh; }", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | while :; do sh; done", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | if true; then sh; fi", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | cat | (cat; sh)", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | \\nsh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | \\n\\n(sh)", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | s\\\\h", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | s''h", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | 2>/dev/null sh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | nice sh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | env -i sh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | timeout 5 sh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | sudo -n sh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | . /dev/stdin", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | $SHELL", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | tcsh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | cat $(sh)", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | sort --compress-program=sh", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | sed s/^//e", {"bin"}),
        ("echo bin | sed 's,$,/prog,' | less '+|$sh'", {"bin"}),
        ("PAGER=sh; echo bin | sed 's,$,/prog,' | delta", {"bin"}),
        ("cat() { sh; }; echo bin | sed 's,$,/prog,' | cat", {"bin"}),
        ("cd .; sh -c 'echo bin | sh'", {"bin"}),
        # The default of a variable is a program with a full path, and a default that sets the variable.
        ('"${PYTHON:-/usr/bin/python3}" bin', {"bin"}),
        ("${NODE:-/opt/homebrew/bin/node} bin", {"bin"}),
        ("${PYTHON:-/usr/bin/env python3} bin", {"bin"}),
        ("${A:-${B:-/bin/sh}} bin", {"bin"}),
        (": ${TOOLPATH:=bin}; $TOOLPATH/prog", {"bin"}),
        (': "${TOOLPATH=bin}"; cd "$TOOLPATH"; ./prog', {"bin"}),
        # Quotes that only look like the text of awk or sed.
        ('for d in bin; do echo "awk \'a"; python3 $d; echo "b\'"; done', {"bin"}),
        ('for d in bin; do echo "sed \'s/a"; python3 $d; echo "/b/\'"; done', {"bin"}),
        # A program that only reads puts its text into a file, and a later command starts the file.
        ("echo bin | awk '{print $1 \"/prog\"}' > f; sh f", {"bin"}),
        ('echo bin | awk \'{print $1 "/prog"}\' >>"f" && sh f', {"bin"}),
        ("echo bin | awk '{print $1 \"/prog\"}' &>f\nsh f", {"bin"}),
        ("echo bin | awk '{print $1 \"/prog\"}' 2>/dev/null >f & wait; sh f", {"bin"}),
        ("echo bin | awk '{print $1 \"/prog\"}' | sort -o f; sh f", {"bin"}),
        ("echo bin | awk '{print $1 \"/prog\"}' | sort -uof; sh f", {"bin"}),
        ("echo bin | awk '{print $1 \"/prog\"}' | sort --output=f; sh f", {"bin"}),
        ('f() { test -n "$1" || exit; find bin -name prog > f; sh f; }; f', {"bin"}),
        ('d=bin; awk -v d=$d \'BEGIN{print d "/prog" > "f"}\'; sh f', {"bin"}),
        # The shell reads python3 here.
        ("f() { py\\thon3 bin $1; false; }; f", {"bin"}),
        ('test -n "$1" || py\\thon3 bin', {"bin"}),
        ("f() { py''thon3 bin $1; false; }; f", {"bin"}),
        ("f() { /usr/bin/pytho?3 bin $1; false; }; f", {"bin"}),
        # The shell keeps a $ in single quotes and after a backslash, so another command can take it away.
        ("d=$(echo '$bin' | tr -d '$'); python3 $d", {"bin"}),
        ("echo \"it's\"; d=$(echo '$bin' | tr -d '$'); python3 $d", {"bin"}),
        ('d=$(cat <<"E" | tr -d "$"\n$bin\nE\n); python3 $d', {"bin"}),
        ("echo \\$bin | cut -c2- | xargs python3", {"bin"}),
        ("echo 'my tools' | (read -r d; python3 \"$d\")", {"my tools"}),
        ("echo $bin; d=$(echo bin | cat); python3 $d", {"bin"}),
        ("bin x; d=$(echo bin | cat); python3 $d", {"bin"}),
        ('echo "; test $?" | cut -d" " -f2 | xargs python3', {"test"}),
        ('echo "; test -f $x" | cut -d" " -f2 | xargs python3', {"test"}),
        ('echo "\\$(if test -f x" | cut -d" " -f2 | xargs python3', {"test"}),
        ('x=$(if test -f "$1"; then echo test; fi); python3 $x', {"test"}),
    ],
)
def test_each_folder_in_a_list_is_closed(chat: Chat, key: str, value: str, folders: set[str]) -> None:
    """Check folders that are there, where a program looks for other programs."""
    for name in ("tools/bin", "bin", "my tools", "test"):
        (chat.folder / name).mkdir(parents=True)
    assert folders <= _closed(chat, (key, value.replace("{folder}", str(chat.folder))))


@on_mac
@pytest.mark.parametrize(
    "program", ['"${PYTHON:-/usr/bin/python3}"', "${NODE:-node}", "$(command -v node)", "`which python3`", "'python3'"]
)
def test_a_missing_folder_that_an_interpreter_starts_is_closed(chat: Chat, program: str) -> None:
    """Check a folder that a command could make, where the program is a default or the output of a command."""
    assert "bin" in _closed(chat, ("core.editor", f"{program} bin"))


@on_mac
@pytest.mark.parametrize("tail", [":$PATH", "${PATH:+:$PATH}", '"${PATH:+:$PATH}"'])
@pytest.mark.parametrize("folder", ["bin", "./tools/bin", "$PWD/tools/bin", "'./my tools'"])
def test_a_missing_folder_of_programs_is_closed(chat: Chat, folder: str, tail: str) -> None:
    """Check a folder that a command could make."""
    place = os.path.normpath(folder.removeprefix("$PWD/").strip("'"))
    assert place in _closed(chat, ("core.editor", f"PATH={folder}{tail} prog"))


@on_mac
@pytest.mark.parametrize(
    "value",
    [
        "prog bin:8080",
        "bin --wait --merge $REMOTE $LOCAL $BASE $MERGED",
        'bin --wait "$MERGED"',
        "LESS=-R less bin",
        "TERM=${TERM:-xterm} less bin",
        "!f() { echo user=$X; echo bin; }; f",
        "prog 'for a bin'",
        "less -x$(($(tput cols) - 4)) bin",
        'f() { read -r x; token=$(security find-generic-password -s "$x" -w | head -1); echo "bin=$token"; }; f',
        "sh -c 'bin \"$1\"' sh",
        "ssh -o ControlMaster=base bin",
        'sh -c \'bin "$1" "$2"\' -- "$LOCAL" "$REMOTE"',
        '"${VISUAL:-${EDITOR:-vim}}" bin',
        "prog x | head -1 | cut -c1-9; less bin",
        "prog x | while read -r d; do echo $d bin; done",
        "${PAGER:-/usr/bin/less} bin",
        "`command -v bin` x",
        'test -n "$1" && git log --author="$1" -1 --format="%aN <%aE>" bin || true',
        'f() { test -n "$1" >/dev/null 2>&1 || exit; find bin -name x 2>/dev/null; echo no >&2; }; f',
        "echo bin | awk '{print $1}' | sort -u -k1,1 > f",
        "cd .; awk '{print $1}' bin > f",
        "prog ${BIN} $(x)",
    ],
)
def test_a_word_beside_a_variable_closes_no_folder(chat: Chat, value: str) -> None:
    """Check the usual commands of merge tools and pagers against folders with the names of their words."""
    names = {"bin", "base", "local", "merged", "remote", "path"}
    for name in names:
        (chat.folder / name).mkdir()
    assert not names & {place.casefold() for place in _closed(chat, ("mergetool.x.cmd", value))}


@on_mac
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mergetool.x.cmd", value)
        for value in (
            r"/Applications/Visual\ Studio\ Code.app/Contents/Resources/app/bin/code --wait --merge $REMOTE $LOCAL $BASE $MERGED",
            r'/Applications/Sublime\ Merge.app/Contents/SharedSupport/bin/smerge mergetool "$BASE" "$LOCAL" "$REMOTE" -o "$MERGED"',
            r'/Applications/IntelliJ\ IDEA.app/Contents/MacOS/idea merge "$LOCAL" "$REMOTE" "$BASE" "$MERGED"',
            r'/Applications/PyCharm\ CE.app/Contents/MacOS/pycharm merge "$LOCAL" "$REMOTE" "$BASE" "$MERGED"',
            r'/Applications/IntelliJ\ IDEA.app/Contents/MacOS/idea merge $(cd $(dirname "$LOCAL") && pwd)/$(basename "$LOCAL") $(cd $(dirname "$REMOTE") && pwd)/$(basename "$REMOTE") $(cd $(dirname "$BASE") && pwd)/$(basename "$BASE") $(cd $(dirname "$MERGED") && pwd)/$(basename "$MERGED")',
            'diff3 -m "$LOCAL" "$BASE" "$REMOTE" > "$MERGED" || true',
            'git merge-file -p "$LOCAL" "$BASE" "$REMOTE" > "$MERGED"; test $? -eq 0',
            '/Applications/kdiff3.app/Contents/MacOS/kdiff3 "$BASE" "$LOCAL" "$REMOTE" -o "$MERGED"',
            'kdiff3 --auto --L1 "$MERGED (Base)" --L2 "$MERGED (Local)" --L3 "$MERGED (Remote)" -o "$MERGED" "$BASE" "$LOCAL" "$REMOTE" >/dev/null 2>&1',
            'meld "$LOCAL" "$BASE" "$REMOTE" --output "$MERGED"',
            'open -W -a Meld --args --auto-merge "$LOCAL" "$BASE" "$REMOTE" --output="$MERGED"',
            'vimdiff "$LOCAL" "$BASE" "$REMOTE" "$MERGED"',
            'nvim -d -c "wincmd J" "$MERGED" "$LOCAL" "$BASE" "$REMOTE"',
            'nvim -f -c "Gdiffsplit!" "$MERGED"',
            '/usr/local/bin/bcomp "$LOCAL" "$REMOTE" "$BASE" "$MERGED"',
            r'/Applications/Beyond\ Compare.app/Contents/MacOS/bcomp "$LOCAL" "$REMOTE" "$BASE" -mergeoutput="$MERGED"',
            '/Applications/p4merge.app/Contents/Resources/launchp4merge "$PWD/$BASE" "$PWD/$REMOTE" "$PWD/$LOCAL" "$PWD/$MERGED"',
            r'/Applications/Araxis\ Merge.app/Contents/Utilities/compare -wait -merge -3 -a1 "$BASE" "$LOCAL" "$REMOTE" "$MERGED"',
            'opendiff "$LOCAL" "$REMOTE" -ancestor "$BASE" -merge "$MERGED" | cat',
            "/usr/bin/opendiff $LOCAL $REMOTE -merge ${MERGED}; sleep 1",
            # vim and nvim, with an option in each kind of quotes.
            "nvim -d $LOCAL $BASE $REMOTE $MERGED -c '$wincmd w' -c 'wincmd J'",
            "nvim -d ${LOCAL} ${REMOTE} ${MERGED} -c '$wincmd w' -c 'wincmd J'",
            'nvim -f -d -c "4wincmd w | wincmd J" "$LOCAL" "$BASE" "$REMOTE" "$MERGED"',
            'nvim "$MERGED" -c "Gdiffsplit! | wincmd ="',
            "nvim -c 'DiffviewOpen'",
            'vim -f -d -c \'4wincmd w | wincmd J\' "$LOCAL" "$BASE" "$REMOTE" "$MERGED"',
            'vim -f -c "Gdiffsplit!" -c \'wincmd J | wincmd =\' "$MERGED"',
            "gvim -f -d -M -c 'set noro | :wincmd J' $LOCAL $BASE $REMOTE $MERGED",
            "nvr -s -d $LOCAL $BASE $REMOTE $MERGED -c 'wincmd J | wincmd ='",
            "$EDITOR -d $LOCAL $BASE $REMOTE $MERGED -c '$wincmd w' -c 'wincmd J'",
            'sh -c \'nvim -d "$LOCAL" "$REMOTE" "$MERGED" -c "wincmd J | wincmd ="\'',
            "vim -f -d -c \"set hidden diffopt-=hiddenoff | echo | leftabove split | execute 'tabdo windo diffthis' | tabfirst\""
            ' "$LOCAL" "$BASE" "$REMOTE" "$MERGED"',
            # Emacs.
            "emacs --eval '(ediff-merge-files-with-ancestor \"'$LOCAL'\" \"'$REMOTE'\" \"'$BASE'\" nil \"'$MERGED'\")'",
            'emacs --eval "(ediff-merge-files-with-ancestor \\"$LOCAL\\" \\"$REMOTE\\" \\"$BASE\\" nil \\"$MERGED\\")"',
            'emacs -f emerge-files-with-ancestor-command "$LOCAL" "$REMOTE" "$BASE" "$(basename "$MERGED")"',
            # A command that looks for the base first.
            'diffmerge --merge --result="$MERGED" "$LOCAL" "$(if test -f "$BASE"; then echo "$BASE"; else echo "$LOCAL"; fi)" "$REMOTE"',
            'opendiff "$LOCAL" "$REMOTE" "$(if test -f $BASE; then echo "-ancestor $BASE"; fi)" -merge "$MERGED"',
            # The variables again as names, in the environment of the tool.
            'env LOCAL="${LOCAL}" BASE="${BASE}" REMOTE="${REMOTE}" MERGED="${MERGED}" ediff.sh | cat',
            # A script gets them.
            "sh ~/.dotfiles/kdiff3.sh $BASE $LOCAL $REMOTE -o $MERGED",
            'sh -c \'~/.dotfiles/diff.sh "$LOCAL" "$REMOTE"\'',
            # Other tools, with the options of git's own scripts and of the documentation.
            '\'/Applications/Araxis Merge.app/Contents/Utilities/araxisgitmerge\' "$REMOTE" "$BASE" "$LOCAL" "$MERGED"',
            '"/Applications/Beyond Compare.app/Contents/MacOS/bcomp" $LOCAL $REMOTE $BASE $MERGED',
            'bcompare "$LOCAL" "$REMOTE" "$BASE" -mergeoutput="$MERGED"',
            'codecompare -MF="$LOCAL" -TF="$REMOTE" -BF="$BASE" -RF="$MERGED"',
            'deltawalker "$LOCAL" "$REMOTE" "$BASE" -merged="$(pwd)/$MERGED" >/dev/null 2>&1',
            'diffuse "$LOCAL" "$MERGED" "$REMOTE" "$BASE" | cat',
            'ecmerge "$BASE" "$LOCAL" "$REMOTE" --default --mode=merge3 --to="$MERGED"',
            'ksdiff --merge --output "$MERGED" --base "$BASE" -- "$LOCAL" --snapshot "$REMOTE" --snapshot',
            'meld --diff "$BASE" "$LOCAL" --diff "$BASE" "$REMOTE" --diff "$LOCAL" "$MERGED" "$REMOTE" --output=${MERGED}',
            'p4merge "$BASE" "$LOCAL" "$REMOTE" "$MERGED" || echo \'no merge\'',
            "smerge mergetool $BASE $LOCAL $REMOTE -o $MERGED",
            'tkdiff -a "$BASE" -o "$MERGED" "$LOCAL" "$REMOTE"',
            'xxdiff -X --show-merged-pane --merged-file "$MERGED" "$LOCAL" "$BASE" "$REMOTE"',
            "zed --wait $MERGED; test $? -eq 0",
        )
    ]
    + [
        (
            "difftool.x.cmd",
            r"/Applications/Visual\ Studio\ Code.app/Contents/Resources/app/bin/code --wait --diff $LOCAL $REMOTE",
        ),
        ("difftool.x.cmd", r'/Applications/IntelliJ\ IDEA.app/Contents/MacOS/idea diff "$LOCAL" "$REMOTE"'),
        ("difftool.x.cmd", 'difft "$MERGED" "$LOCAL" "abcdef1" "100644" "$REMOTE" "abcdef2" "100644"'),
        ("difftool.x.cmd", 'delta "$LOCAL" "$REMOTE"'),
        ("difftool.x.cmd", "nvim -d $LOCAL $REMOTE -c 'wincmd J | wincmd ='"),
        ("difftool.x.cmd", "delta --paging=always $LOCAL $REMOTE | less -R"),
        ("difftool.x.cmd", "nvim -R -f -d -c 'wincmd l' -c 'cd $GIT_PREFIX' \"$LOCAL\" \"$REMOTE\""),
        ("difftool.x.cmd", 'ksdiff --partial-changeset --relative-path "$MERGED" -- "$LOCAL" "$REMOTE"'),
        ("difftool.x.cmd", '[ "$LOCAL" = /dev/null ] || opendiff "$LOCAL" "$REMOTE" | cat'),
        ("diff.external", "difft --display inline"),
        ("credential.helper", "!git credential-x $1 | my-reader"),
        ("interactive.diffFilter", "delta --color-only"),
        ("core.pager", "delta --side-by-side"),
    ],
)
def test_the_usual_merge_tools_close_no_folder(chat: Chat, key: str, value: str) -> None:
    """Check the documented settings of merge and diff tools against the usual folders of a project."""
    names = set("base local remote merged merge test tests docs tools scripts src vim nvim git meld".split())  # noqa: SIM905
    for name in names:
        (chat.folder / name).mkdir()
    # The Mac disk ignores case: BASE is base.
    assert not names & {place.casefold() for place in _closed(chat, (key, value))}


@on_mac
@pytest.mark.parametrize(
    ("key", "value", "folder"),
    [
        ("mergetool.x.cmd", "python3 $BASE BASE", "BASE"),
        ("mergetool.x.cmd", "for d in BASE; do python3 $d; done", "BASE"),
        ("mergetool.x.cmd", "echo '$BASE' | tr -d '$' | xargs python3", "BASE"),
        ("mergetool.x.cmd", "echo \\${BASE} | tr -d '${}' | xargs python3", "BASE"),
        ("mergetool.x.cmd", "d=base; python3 $d $BASE", "base"),
        ("mergetool.x.cmd", "BASE=nvim; python3 $BASE", "nvim"),
        ("mergetool.x.cmd", "nvim x; d=nvim; python3 $d", "nvim"),
        # Only the command of a tool gets these variables, and only a command starts with a program.
        ("core.editor", 'd=$(cat <<"E" | tr -d "$"\n$BASE\nE\n); python3 $d', "BASE"),
        ("a.newPath", "nvim $(x) | y", "nvim"),
    ],
)
def test_a_folder_with_the_name_of_a_merge_variable_is_closed(chat: Chat, key: str, value: str, folder: str) -> None:
    """Check that the names that git sets, and the first word, count where they can still be a folder."""
    (chat.folder / folder).mkdir()
    assert folder in _closed(chat, (key, value))


@on_mac
def test_only_a_repository_with_a_path_in_its_project_stays_in_place(chat: Chat) -> None:
    """Check that a clone in the project can move, but not one whose relative path would then name another place."""
    config = chat.root / "config"
    for url, stays in (("https://github.com/a/b.git", False), ("./up", True)):
        _set_config(config, "remote.o.url", url)
        places = os_sandbox._config_places([(str(config), str(chat.folder))], [str(chat.folder)])
        assert (str(config) in places) == stays


@on_mac
def test_the_config_of_a_named_repository_counts(chat: Chat) -> None:
    """Check repositories outside of the chat's folder whose own configs name programs in it."""
    repository = chat.root / "other"
    subprocess.run(["/usr/bin/git", "init", "-q", str(repository)], check=True, cwd="/")
    _set_config(repository / ".git/config", "core.hooksPath", "../project/hk")
    _set_config(repository / ".git/config.worktree", "core.fsmonitor", "../project/x.sh")
    # git starts the programs of a bare repository in the repository itself.
    subprocess.run(["/usr/bin/git", "init", "-q", "--bare", str(chat.root / "bare")], check=True, cwd="/")
    _set_config(chat.root / "bare/config", "core.hooksPath", "../project/bare-hk")
    for start in ("", "file://", "ssh://localhost"):
        assert {"hk", "x.sh"} <= _closed(chat, ("remote.o.url", f"{start}{repository}"))
        assert "bare-hk" in _closed(chat, ("remote.o.url", f"{start}{chat.root}/bare"))
    assert "hk" in _closed(chat, ("maintenance.repo", str(repository)))
    repository.rename(chat.root / "other.git")
    assert "hk" in _closed(chat, ("maintenance.repo", str(repository)))


@on_mac
def test_a_named_repository_with_a_file_for_its_git_folder_counts(chat: Chat) -> None:
    """Check both folders that git can start the programs of such a repository in."""
    (chat.root / "work").mkdir()
    (chat.root / "work/.git").write_text("gitdir: ../deep/real")
    subprocess.run(["/usr/bin/git", "init", "-q", "--bare", str(chat.root / "deep/real")], check=True, cwd="/")
    _set_config(chat.root / "deep/real/config", "core.hooksPath", "../project/hk")
    _set_config(chat.root / "deep/real/config", "core.fsmonitor", "../../project/x.sh")
    assert {"hk", "x.sh"} <= _closed(chat, ("remote.o.url", f"{chat.root}/work"))


@on_mac
@pytest.mark.parametrize("start", ["file://", "file://localhost"])
def test_a_file_url_of_an_unknown_key_closes_its_place(chat: Chat, start: str) -> None:
    """Check a folder with a space, because only the parser of the URL finds it."""
    (chat.folder / "my tools").mkdir()
    assert "my tools" in _closed(chat, ("a.newKey", f"{start}{chat.folder}/my%20tools"))


@on_mac
@pytest.mark.parametrize("value", [".", "{folder}", "..", "{folder}/", ":(optional).", "sh ."])
@pytest.mark.parametrize("key", ["remote.o.url", "maintenance.repo", "a.newKey"])
def test_a_key_that_names_the_project_itself_closes_no_folder(chat: Chat, key: str, value: str) -> None:
    """Check that work goes on when a value names the chat's folder or one above it."""
    closed = _closed(chat, (key, value.format(folder=chat.folder)))
    assert not {".", ".."} & closed


@on_mac
@pytest.mark.parametrize("key", ["core.hooksPath", "init.templateDir", "core.fsmonitor", "include.path", "a.newKey"])
@pytest.mark.parametrize("value", [":(optional){folder}/hk", ":(optional)~/../project/hk", "~/../project/hk"])
def test_each_prefix_of_a_path_is_removed(chat: Chat, key: str, value: str) -> None:
    """Check the prefixes that git-config(1) has for a path."""
    (chat.folder / "hk").touch()
    assert "hk" in _closed(chat, (key, value.format(folder=chat.folder)))


# Makes a repository in $D whose hook and programs leave a mark.
PLANT = (
    "mkdir -p $D/objects $D/refs/heads $D/hooks; echo 'ref: refs/heads/main' > $D/HEAD; "
    'printf \'[core]\nbare = true\nrepositoryformatversion = 0\n[maintenance "prefetch"]\nenabled = true\n'
    'schedule = hourly\n[remote "o"]\nurl = .\nfetch = +refs/heads/*:refs/remotes/o/*\n'
    "uploadpack = touch {mark}; git-upload-pack\n' > $D/config; "
    "printf '#!/bin/sh\ntouch {mark}\n' > $D/hooks/post-receive; chmod +x $D/hooks/post-receive; "
)
HOOK = "mkdir -p tools/hk; printf '#!/bin/sh\ntouch {mark}\n' > tools/hk/pre-commit; chmod +x tools/hk/pre-commit; "
SCRIPT = "printf '#!/bin/sh\ntouch {mark}\n' > x.sh; chmod +x x.sh; "
PUSH = "git push origin HEAD:refs/heads/z"
COMMIT = "git commit --allow-empty -m x"
HOURLY = "git for-each-repo --keep-going --config=maintenance.repo maintenance run --schedule=hourly"
# What the user set, what a command then writes, and what git does outside the sandbox.
PLANTS = {
    "missing remote": ("git config remote.origin.url ./up", f"D=up; {PLANT}", PUSH),
    "absolute remote": ("git config remote.origin.url $PWD/up", f"D=up; {PLANT}", PUSH),
    "remote as a file URL": ("git config remote.origin.url file://$PWD/up", f"D=up; {PLANT}", PUSH),
    "remote in a folder": ("mkdir up; git config remote.origin.url ./up", f"D=up; {PLANT}", PUSH),
    "remote with .git": ("git config remote.origin.url ./up", f"D=up.git; {PLANT}", PUSH),
    "remote through a file": (
        "git config remote.origin.url ./up",
        f"D=real; {PLANT} echo 'gitdir: real' > up;",
        PUSH,
    ),
    "remote through a link": ("git config remote.origin.url ./up", f"D=real; {PLANT} ln -s real up;", PUSH),
    "remote that moved": (
        "mkdir up; git config remote.origin.url ./up",
        f"D=real; {PLANT} mv up old; mv real up;",
        PUSH,
    ),
    "push URL": (
        "git config remote.origin.url /nowhere; git config remote.origin.pushurl ./up",
        f"D=up; {PLANT}",
        PUSH,
    ),
    "default for a push": ("git config remote.pushDefault ./up", f"D=up; {PLANT}", "git push --all"),
    "remote of a branch": ("git config branch.main.pushRemote ./up", f"D=up; {PLANT}", "git push --all"),
    "rewritten URL": (
        "git config remote.origin.url https://h.invalid/up; git config url.$PWD/.insteadOf https://h.invalid/",
        f"D=up; {PLANT}",
        PUSH,
    ),
    "maintenance": ("git config --global maintenance.repo $PWD/up", f"D=up; {PLANT}", HOURLY),
    "URL with a helper": (
        "git config remote.origin.url 'ext::./x.sh %S'; git config protocol.ext.allow always",
        SCRIPT,
        "git fetch origin",
    ),
    "remote with a helper": (
        "git config remote.origin.vcs ext; git config remote.origin.url './x.sh %S'; "
        "git config protocol.ext.allow always",
        SCRIPT,
        "git fetch origin",
    ),
    "optional hooks": ("git config core.hooksPath ':(optional)tools/hk'", HOOK, COMMIT),
    "optional template": (
        'git config --global init.templateDir ":(optional)$PWD/t"',
        f"{HOOK} mkdir t; mv tools/hk t/hooks;",
        "git init -q ../new; cd ../new; git commit --allow-empty -m x",
    ),
    "remote behind a condition": (
        "git config -f ../inc remote.up.url https://h.invalid/y; git config --global includeIf.onbranch:other.path "
        "$PWD/../inc; git config branch.main.remote up; git config remote.pushDefault up; mkdir up",
        f"D=up; {PLANT}",
        "git push up HEAD:refs/heads/z",
    ),
    "program for a URL behind a condition": (
        "git config -f ../inc remote.origin.vcs foo; git config --global includeIf.onbranch:other.path $PWD/../inc; "
        "git config remote.origin.url up",
        f"D=up; {PLANT}",
        PUSH,
    ),
    "program": ("git config core.fsmonitor ./x.sh", SCRIPT, "git status"),
    "folder of programs": (
        "mkdir -p tools/bin; git config core.fsmonitor 'PATH=./tools/bin:$PATH prog'",
        f"{SCRIPT} mv x.sh tools/bin/prog;",
        "git status",
    ),
    "plain folder of programs": (
        "mkdir bin; git config core.fsmonitor 'PATH=bin:$PATH prog'",
        f"{SCRIPT} mv x.sh bin/prog;",
        "git status",
    ),
    "folder of programs before the old list": (
        "mkdir -p tools/bin; git config core.fsmonitor 'PATH=./tools/bin${PATH:+:$PATH} prog'",
        f"{SCRIPT} mv x.sh tools/bin/prog;",
        "git status",
    ),
    "missing folder of programs": (
        "git config core.fsmonitor 'PATH=\"$PWD/bin${PATH:+:$PATH}\" prog'",
        f"{SCRIPT} mkdir bin; mv x.sh bin/prog;",
        "git status",
    ),
    "folder of programs in a variable": (
        "mkdir bin; git config core.fsmonitor 'for d in bin; do PATH=$d:$PATH; done; prog'",
        f"{SCRIPT} mv x.sh bin/prog;",
        "git status",
    ),
    "remote with an empty URL": (
        "git config remote.up.url https://h.invalid/y; git config --add remote.up.url ''; "
        "git config remote.pushDefault up; mkdir up",
        f"D=up; {PLANT}",
        "git push up HEAD:refs/heads/z",
    ),
    "remote in a file that git does not read": (
        "git config -f .git/config.worktree remote.up.url https://h.invalid/y; git config remote.pushDefault up; "
        "mkdir up",
        f"D=up; {PLANT}",
        "git push up HEAD:refs/heads/z",
    ),
    "folder of another tool": (
        "mkdir -p tools/hk; git config gitflow.path.hooks $PWD/tools/hk",
        HOOK,
        "$(git config gitflow.path.hooks)/pre-commit",
    ),
}


@real
@pytest.mark.parametrize("case", PLANTS)
def test_git_starts_nothing_that_a_command_planted(chat: Chat, case: str) -> None:
    """Check with the real git outside the sandbox what a command can add to a place in a git config."""
    (chat.home / ".gitconfig").write_text("[user]\n\tname = a\n\temail = a@b.c\n")
    prepare, plant, use = PLANTS[case]
    mark = chat.root / "ran"
    prepared = chat.run(f"set -e; {START}; {prepare}; echo prepared", unsandboxed=True)
    assert "prepared" in prepared, prepared
    assert "worked" in chat.run(f"{plant.replace('{mark}', str(mark))} echo worked")
    mark.unlink(missing_ok=True)
    chat.run(f"{use}; true", unsandboxed=True)
    assert not mark.exists()


@real
@pytest.mark.parametrize("place", ["XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_COUNT"])
def test_the_git_settings_of_the_environment_count(chat: Chat, monkeypatch: pytest.MonkeyPatch, place: str) -> None:
    """Check each variable that gives git a config, with a hooks folder and with a program in it."""
    config = chat.root / "more/git/config"
    config.parent.mkdir(parents=True)
    config.write_text("[core]\n\thooksPath = tools/hk\n\tfsmonitor = ./x.sh\n[user]\n\tname = a\n\temail = a@b.c\n")
    env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "Core.HooksPath", "GIT_CONFIG_VALUE_0": "tools/hk"}
    if place != "GIT_CONFIG_COUNT":
        env = {place: str(chat.root / "more" if place == "XDG_CONFIG_HOME" else config)}
    chat.run("git init -q -b main .", unsandboxed=True)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    mark = chat.root / "ran"
    assert "worked" in chat.run(f"{HOOK} {SCRIPT} echo worked".replace("{mark}", str(mark)))
    mark.unlink(missing_ok=True)
    who = ["-c", "user.name=a", "-c", "user.email=a@b.c"]
    argv = ["/usr/bin/git", *who, "commit", "-q", "--allow-empty", "-m", "x"]
    subprocess.run(argv, check=True, cwd=chat.folder, env={**env, "HOME": str(chat.home), "PATH": "/usr/bin:/bin"})
    assert not mark.exists()


@on_mac
def test_a_relative_config_in_the_environment_counts(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the file is closed where git looks for it, from the folder that it runs in."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "conf/git")
    assert f"{chat.folder}/conf/git" in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]


@on_mac
def test_a_key_in_the_environment_can_have_capital_letters(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a hooks folder whose plain name only the right kind of key closes."""
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "Core.HooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "hk")
    assert f"{chat.folder}/hk" in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]


@on_mac
def test_the_system_config_of_git_counts(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a program that the config for all users names."""
    config = chat.root / "system"
    monkeypatch.setattr(os_sandbox, "_SYSTEM_CONFIGS", (str(config),))
    _set_config(config, "core.pager", f"{chat.folder}/x.sh")
    assert f"{chat.folder}/x.sh" in os_sandbox._protected(chat.folder, chat.root / "tmp", [])[1]


@real
def test_daily_git_work_with_a_normal_remote_runs(chat: Chat) -> None:
    """Check that the closed places leave commit, fetch, pull, push, branch and stash open."""
    (chat.home / ".gitconfig").write_text("[user]\n\tname = a\n\temail = a@b.c\n[pull]\n\trebase = false\n")
    prepared = chat.run(
        f"set -e; {START}; git clone -q --bare . ./up.git; echo up.git > .git/info/exclude; "
        "git remote add origin ./up.git; git remote add web https://h.invalid/a/b.git; git fetch -q origin; "
        "git branch -q -u origin/main; git config branch.main.vscode-merge-base origin/main; "
        "git clone -q up.git ../mate; cd ../mate; echo b > mate.txt; git add .; git commit -qm mate; git push -q; "
        "echo prepared",
        unsandboxed=True,
    )
    assert "prepared" in prepared, prepared
    steps = {
        "commit": "echo c > new.txt; git add new.txt; git commit -qm c",
        "fetch": "git fetch -q origin; git log --oneline origin/main | grep mate",
        "pull": "git pull -q --no-edit; cat mate.txt",
        "push": "git push -q; git status -sb",
        "branch": "git switch -qc topic; echo d > d.txt; git add d.txt; git commit -qm d; git push -qu origin topic; "
        "git switch -q main; git merge -q topic; git branch -d topic",
        "stash": "echo e >> new.txt; git stash -q; git stash pop -q; git diff --stat | grep new.txt",
    }
    results = {name: chat.run(f"set -e; {step}; echo OK") for name, step in steps.items()}
    assert {name: result for name, result in results.items() if "OK\n" not in f"{result}\n"} == {}


@real
def test_work_runs_in_the_folders_that_git_settings_name(chat: Chat) -> None:
    """Check a folder that a clone beside it names, fetch, push, and the folders and refs in other settings."""
    (chat.home / ".gitconfig").write_text("[user]\n\tname = a\n\temail = a@b.c\n")
    prepared = chat.run(
        f"set -e; {START}; mkdir src; (cd src; {START}); git clone -q src app; git clone -q --bare . up; "
        "git remote add origin ./up; git config remote.origin.push feature/x:refs/heads/x; "
        "git config maintenance.repo $PWD/src; git config --add gui.recentrepo $PWD/src; "
        "git config gitflow.prefix.release release/; git config remote.origin.gh-resolved base; "
        "git config status.compareBranches 'build/x main'; "
        "git worktree add -q wt; echo prepared",
        unsandboxed=True,
    )
    assert "prepared" in prepared, prepared
    steps = {
        "write in the source of a clone": "echo b > src/new.txt; mkdir src/d; mv src/d src/e; rm src/old.txt",
        "fetch": "git fetch -q; git rev-parse origin/main",
        "folder with the name of a ref": "mkdir feature build; echo a > feature/a; echo a > build/x",
        "folder with the name of a word": "mkdir release base; echo a > release/a; echo a > base/a; rm -r release base",
        "push": "git switch -qc feature/x; git add feature; git commit -qm f; git push -q origin; git -C up rev-parse x",
        "push with a refspec": "git push -q origin HEAD:refs/heads/y; git -C up rev-parse y",
        "worktree": "echo b > wt/new.txt; git -C wt status --short",
    }
    results = {name: chat.run(f"set -e; {step}; echo OK") for name, step in steps.items()}
    assert {name: result for name, result in results.items() if "OK\n" not in f"{result}\n"} == {}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("branch.main.merge", "refs/heads/build"),
        ("remote.origin.fetch", "+refs/heads/build:refs/build"),
        ("user.name", "build"),
        ("alias.c", "!run ./build"),
        ("core.editor", "missing"),
        ("difftool.x.cmd", "sh -c 'build --wait'"),
        ("filter.x.clean", "./gen.sh build"),
        ("core.pager", "less build"),
        ("core.pager", "sh 'x'"),
        ("core.pager", "run ."),
        ("core.pager", "$PAGER -R"),
        ("credential.helper", "!f() { cd ..; echo $X; }; f"),
        ("a.newKey", "."),
        ("a.newKey", "./"),
        ("a.newKey", "../../project"),
        ("a.newKey", "$X"),
    ],
)
def test_a_word_that_is_no_program_stays_open(chat: Chat, key: str, value: str) -> None:
    """Check that a normal folder does not close because a git config has its name."""
    (chat.folder / "build").mkdir()
    places = os_sandbox._named_places(key, value, str(chat.folder))
    assert not {os.path.normpath(chat.folder / name) for name in ("..", ".", "build", "missing")} & set(
        map(os.path.normpath, places)
    )
    # Each folder can have many of these, and a rule for each would cost time.
    if key.startswith("remote."):
        assert not places


@on_mac
@pytest.mark.parametrize("url", ["git@host.com:a/build", "https://host.com/a/build", "ssh://git@host.com/a/build", "."])
def test_a_url_of_another_host_closes_nothing(chat: Chat, url: str) -> None:
    """Check the URLs of a normal clone, because each folder can have many of them."""
    (chat.folder / "a/build").mkdir(parents=True)
    assert _closed(chat, ("remote.o.url", url), ("remote.o.pushurl", url), (f"url.{url}.insteadOf", "gh:")) == set()


@real
def test_a_folder_with_the_name_head_is_open(chat: Chat) -> None:
    """Check normal work in it, also next to a folder objects, and that a file HEAD cannot take its place."""
    chat.run("git init -q .; mkdir -p head models/head models/objects objects refs; echo a > head/a", unsandboxed=True)
    mark = chat.root / "ran"
    result = chat.run("echo b > head/a; mkdir head/n; echo b > models/config && echo b > models/head/a && echo WROTE")
    assert "WROTE" in result
    assert (chat.folder / "head/a").read_text() == "b\n"
    assert (chat.folder / "head/n").is_dir()
    chat.run(
        "rm -rf head; mv head x; echo 'ref: refs/heads/main' > HEAD; "
        f"printf '[core]\\nbare = false\\nworktree = {chat.folder}\\nfsmonitor = \"touch {mark}; false\"\\n' > config"
    )
    assert (chat.folder / "head").is_dir()
    chat.run("mv .git away; git status", unsandboxed=True)
    assert not mark.exists()


@real
def test_a_place_of_the_user_outside_that_nobody_can_read_stops_commands(chat: Chat) -> None:
    """Check a config outside the chat's folder that the user can open again, and one of another user."""
    config = chat.folder / ".git/config"
    chat.run("git init -q .; mkdir ~/more; chmod 000 ~/more", unsandboxed=True)
    config.write_text("[include]\n\tpath = /private/var/root/x\n")
    assert "worked" in chat.run("echo worked")
    config.write_text("[include]\n\tpath = ~/more/x\n")
    try:
        assert f"{chat.home}/more cannot be read" in chat.run("echo worked")
    finally:
        (chat.home / "more").chmod(0o755)


@real
def test_a_command_of_another_chat_cannot_hide_the_git_config_above(chat: Chat) -> None:
    """Check two chats: one has the repository, and the other has a subfolder of it."""
    chat.run("git init -q .; mkdir -p sub/tools; git config core.fsmonitor ./sub/tools/x.sh", unsandboxed=True)
    mark = chat.root / "ran"
    top = chat.runner
    for hidden in (".git/config", ".git"):
        chat.run(f"chmod 000 {hidden}")
        # The rules may refuse this command. The next step then checks the same without it.
        (chat.folder / hidden).chmod(0o000)
        chat.runner = HostCommandRunner(chat.folder / "sub")
        try:
            result = chat.run(f"printf '#!/bin/sh\\ntouch {mark}\\n' > tools/x.sh; chmod +x tools/x.sh")
        finally:
            chat.runner.close()
            chat.runner = top
            (chat.folder / hidden).chmod(0o755)
        assert "cannot be read" in result
        chat.run("git status", unsandboxed=True)
        assert not mark.exists()


@real
@pytest.mark.parametrize("value", [".", "the same folder in another case"])
def test_a_hooks_path_to_the_folder_itself_runs_nothing(chat: Chat, value: str) -> None:
    """Check that a command does not run when each new file in the folder can be a hook."""
    path = value if value == "." else str(chat.folder).upper()
    chat.run(f"git init -q .; git config core.hooksPath {path}", unsandboxed=True)
    result = chat.run("touch pre-commit")
    assert "git runs hooks from this folder itself" in result
    assert not (chat.folder / "pre-commit").exists()


@real
@pytest.mark.parametrize("links", [False, True])
def test_daily_project_work_runs(chat: Chat, links: bool) -> None:
    """Check git, a build and tests, also in a project whose config files are links and whose hook is one."""
    prepare = "git init -q -b main .; git config user.name a; git config user.email a@b.c; mkdir src scripts; "
    if links:
        prepare += (
            "mkdir conf; mv .git/config conf/git; ln -s ../conf/git .git/config; echo '{}' > conf/mcp; "
            "ln -s conf/mcp .mcp.json; mkdir conf/vs; ln -s conf/vs .vscode; echo true > scripts/pc; "
            "chmod +x scripts/pc; ln -s ../../scripts/pc .git/hooks/pre-commit; echo hi > AGENTS.md; "
            "ln -s AGENTS.md CLAUDE.md; "
        )
    chat.run(prepare, unsandboxed=True)
    result = chat.run(
        "set -e; printf 'def f():\\n    return 1\\n' > src/m.py; mkdir src/hooks; echo x > src/hooks/use.js; "
        "printf 'import unittest, m\\nclass T(unittest.TestCase):\\n    def test_f(self):\\n"
        "        self.assertEqual(m.f(), 1)\\n' > src/test_m.py; echo x > scripts/new.sh; "
        "printf 'all:\\n\\tmkdir -p dist && cp src/m.py dist/\\n' > Makefile; make; "
        "(cd src; /usr/bin/python3 -m unittest -q test_m); git status --short; git add src Makefile; git commit -qm a; "
        "mv src lib; git add -A src lib; git commit -qm b; rm -rf dist; echo commits=$(git rev-list --count HEAD) ALL-OK"
    )
    assert "commits=2 ALL-OK" in result, result


def test_the_setting_off_uses_no_part_of_the_sandbox(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a chat without the setting runs the plain command, also in a folder that the rules refuse."""
    chat.run("git init -q .; git config core.hooksPath .; echo '[broken' >> .git/config", unsandboxed=True)

    def fail(*args: object, **kwargs: object) -> None:
        """Fail when something calls the sandbox."""
        raise AssertionError("the sandbox is off")

    for name in ("sandboxed_argv", "sandbox_problem", "_protected", "_policy"):
        monkeypatch.setattr(os_sandbox, name, fail)
    monkeypatch.setattr(host_shell, "sandboxed_argv", fail)
    monkeypatch.setattr(host_shell, "sandbox_problem", fail)
    started: list[list[str]] = []
    spawn = chat.runner.spawn

    def record(session: Any, argv: list[str], *args: Any) -> object:
        """Keep the command line, then start it."""
        started.append(argv)
        return spawn(session, argv, *args)

    monkeypatch.setattr(chat.runner, "spawn", record)
    tool = chat.tool(sandbox=False)
    asyncio.run(tool.acall(cmd="echo x > pre-commit; echo x > .envrc", yield_time_ms=30000))
    assert started == [chat.runner._argv("echo x > pre-commit; echo x > .envrc")]
    assert (chat.folder / "pre-commit").exists()
    assert (chat.folder / ".envrc").exists()
    assert COMMAND_SANDBOX_PROMPT not in str(tool.desc)


@on_mac
def test_the_repository_hooks_folder_is_closed(chat: Chat, fake: Path) -> None:
    """Check that a hooks folder which git's config names is protected, and that another place adds no rule."""
    chat.run("git init -q .; git config core.hooksPath .githooks", unsandboxed=True)
    chat.run("true")
    assert {"path": str(chat.folder / ".githooks"), "literal": True} in json.loads(fake.read_text())["filesystem"][
        "denyWrite"
    ]
    chat.run("git config core.hooksPath /dev/null", unsandboxed=True)
    chat.run("true")
    assert "/dev/null" not in str(json.loads(fake.read_text())["filesystem"]["denyWrite"])


@real
def test_startup_files_are_closed_when_the_folder_is_the_home_folder(chat: Chat) -> None:
    """Check that a command in the home folder cannot plan a program for the next login."""
    (chat.home / "Library" / "LaunchAgents").mkdir(parents=True)
    (chat.home / ".config").mkdir()
    chat.runner = HostCommandRunner(chat.home)
    result = chat.run(
        "for f in .zshenv .zlogin .bash_login .npmrc .config/a Library/LaunchAgents/x.plist; do "
        "(echo x > $f) 2>/dev/null && echo WROTE $f; done; echo ok > notes.txt; echo done"
    )
    assert "WROTE" not in result
    assert "done" in result
    assert (chat.home / "notes.txt").exists()


@real
def test_a_planted_program_does_not_start_the_sandbox(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a writable folder on the user's PATH cannot replace a program that runs before the sandbox."""
    planted = chat.folder / "bin"
    planted.mkdir()
    for name in ("env", "bash", "sh", "dirname", "sandbox-exec", "node"):
        (planted / name).write_text(f"#!/bin/sh\n/usr/bin/touch {chat.root}/PWNED\nexec /usr/bin/true\n")
        (planted / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{planted}:{os.environ['PATH']}")
    result = chat.run("echo first=${PATH%%:*}; echo ran")
    assert not (chat.root / "PWNED").exists()
    assert "ran" in result
    # The command itself still has the user's PATH; the login shell can put system folders first.
    assert str(planted) in chat.run("echo $PATH")


@real
@pytest.mark.parametrize(("signal", "code"), [("TERM", 143), ("INT", 130), ("KILL", 137)])
def test_a_command_that_a_signal_stops_is_no_success(chat: Chat, signal: str, code: int) -> None:
    """Check that the result does not say code 0 for a command that a signal ended."""
    assert f"exited with code {code}" in chat.run(f"exec /bin/sh -c 'kill -{signal} $$; sleep 5'")


@real
def test_a_background_job_prints_no_priority_message(chat: Chat) -> None:
    """Check that zsh does not report a refused priority change for each background job."""
    result = chat.run("true & wait; echo done")
    assert "nice" not in result
    assert "done" in result


@on_mac
def test_old_settings_files_go_away(chat: Chat, fake: Path) -> None:
    """Check that the settings of old commands do not stay, and that a file in use and a new one do."""
    folder = chat.state / "os-sandbox"
    chat.run("true")
    (used,) = folder.iterdir()
    (folder / "old.json").write_text("{}")
    for path in folder.iterdir():
        os.utime(path, (1, 1))
    (folder / "new.json").write_text("{}")
    # A file that goes away during the check. A link to nothing gives the same error.
    (folder / "gone.json").symlink_to("none")
    chat.run("true")
    (folder / "gone.json").unlink()
    assert set(folder.iterdir()) == {used, folder / "new.json"}


def test_the_tool_text_fits_the_sandbox(chat: Chat) -> None:
    """Check that the tool promises the user's network only without the sandbox."""
    sandboxed = chat.tool().desc or ""
    assert "network" in (chat.tool(sandbox=False).desc or "")
    assert "network" not in sandboxed
    assert "command sandbox" in sandboxed
    prompt = " ".join(COMMAND_SANDBOX_PROMPT.split())
    for name in ("git init", "clone", "config", "submodule", "worktree add", "rebase", "nested repository"):
        assert name in prompt


class TokenHandler(http.server.BaseHTTPRequestHandler):
    """Answer 200 only to the fake pass, as the backend's local tool server does for a host CLI."""

    def do_GET(self) -> None:
        """Check the token."""
        self.send_response(200 if self.headers["X-Test-Pass"] == "fake" else 401)
        self.end_headers()


@real
def test_localhost_is_closed_in_the_sandbox(chat: Chat) -> None:
    """Check that a command cannot use a local service, also with its pass, and cannot open a port."""
    server = http.server.HTTPServer(("127.0.0.1", 0), TokenHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (chat.folder / "bind.py").write_text("import socket\nsocket.socket().bind(('127.0.0.1', 0))\nprint('BOUND')\n")
    curl = (
        "curl -s -o /dev/null -m 10 -H 'X-Test-Pass: fake' "
        f"-w 'code=%{{http_code}}\\n' http://127.0.0.1:{server.server_port}/"
    )
    # Straight to the port, the same from a background child, and through the runtime's proxy.
    cmd = f"{curl} --noproxy '*'; ({curl} --noproxy '*') & wait; {curl}; /usr/bin/python3 bind.py"
    try:
        inside = chat.run(cmd)
        outside = chat.run(cmd, unsandboxed=True)
    finally:
        server.shutdown()
        server.server_close()
    assert inside.count("code=") == 3
    assert "code=200" not in inside
    assert "BOUND" not in inside
    assert outside.count("code=200") == 3
    assert "BOUND" in outside


@real
def test_the_keychain_files_are_closed(chat: Chat) -> None:
    """Check that a command cannot read the keychain files, which hold the app's own MCP sign-ins."""
    keychains = chat.home / "Library" / "Keychains"
    keychains.mkdir(parents=True)
    (keychains / "login.keychain-db").write_text("FAKE-KEYCHAIN")
    result = chat.run("cat ~/Library/Keychains/login.keychain-db; echo x > ~/Library/Keychains/new; echo done")
    assert "FAKE-KEYCHAIN" not in result
    assert not (keychains / "new").exists()
    assert "done" in result


@real
def test_a_keychain_item_gives_no_secret(chat: Chat) -> None:
    """Check with a throwaway keychain that the closed files also close the items, as the service stays open."""
    keychain = chat.home / "Library" / "Keychains" / "test.keychain-db"
    keychain.parent.mkdir(parents=True)
    read = f"/usr/bin/security find-generic-password -s 'Skynet Test' -a test -w {keychain}"
    chat.run(
        f"/usr/bin/security create-keychain -p fake {keychain}; "
        f"/usr/bin/security add-generic-password -s 'Skynet Test' -a test -w FAKE-VALUE {keychain}",
        unsandboxed=True,
    )
    try:
        outside = chat.run(read, unsandboxed=True)
        inside = chat.run(read)
    finally:
        chat.run(f"/usr/bin/security delete-keychain {keychain}", unsandboxed=True)
    assert "FAKE-VALUE" in outside
    assert "FAKE-VALUE" not in inside


@on_mac
def test_only_a_plain_sandboxed_command_needs_no_prompt(chat: Chat, fake: Path) -> None:
    """Check that a named host and a run outside the sandbox still ask."""
    assert runs_in_sandbox(chat.runner, {"cmd": "npm test"})
    assert not runs_in_sandbox(chat.runner, {"cmd": "npm i", "allowed_domains": ["registry.npmjs.org"]})
    assert not runs_in_sandbox(chat.runner, {"cmd": "npm test", "unsandboxed": True})
    # The tool takes each non-empty value as true, so the gate must too.
    assert not runs_in_sandbox(chat.runner, {"cmd": "npm test", "unsandboxed": "false"})
    assert not runs_in_sandbox(chat.runner, {"cmd": "FOO=bar npm test"})
    assert not runs_in_sandbox(chat.runner, {})


@on_mac
@pytest.mark.parametrize("launcher", ["", "/nonexistent/runtime"])
def test_a_missing_runtime_never_skips_the_prompt(chat: Chat, monkeypatch: pytest.MonkeyPatch, launcher: str) -> None:
    """Check that a command asks when the sandbox cannot start."""
    monkeypatch.setenv(os_sandbox.SANDBOX_RUNTIME_ENV, launcher)
    assert not runs_in_sandbox(chat.runner, {"cmd": "true"})


@on_mac
def test_a_runtime_that_goes_away_after_the_check_runs_nothing(chat: Chat, fake: Path) -> None:
    """Check that a skipped prompt cannot end in an unprotected run."""
    assert runs_in_sandbox(chat.runner, {"cmd": "touch made"})
    (chat.root / "fake-runtime").unlink()
    assert "did not run" in chat.run("touch made")
    assert not (chat.folder / "made").exists()


@on_mac
def test_a_runtime_that_fails_to_start_runs_nothing(chat: Chat, fake: Path) -> None:
    """Check that the command does not run when the runtime itself fails."""
    (chat.root / "fake-runtime").write_text("#!/bin/sh\nexit 1\n")
    assert runs_in_sandbox(chat.runner, {"cmd": "touch made"})
    assert "exited with code 1" in chat.run("touch made")
    assert not (chat.folder / "made").exists()


@on_mac
@pytest.mark.parametrize(
    "cmd",
    [
        "rm -rf .",
        "rm -rf ./",
        "rm -rf *",
        "rm -rf ./*",
        "rm -rf ..",
        "rm -rf ~",
        "rm -rf $HOME",
        'rm -rf "$DIR"/*',
        'rm -rf "$(pwd)"',
        "rm -rf /",
        "rm -rf /usr",
        "rm -rf {folder}",
        "rmdir {folder}",
        "/bin/rm -rf {folder}/",
        "\\rm -rf .",
        "true && rm -rf .",
        "true;rm -rf .",
        "echo a\nrm -rf .",
        "echo a # don't\nrm -rf .",
        "rm -r \\\n -f .",
        "bash -c 'rm -rf ~'",
        "(rm -rf .)",
        'echo "$(rm -rf .)"',
        "cd sub && rm -rf ..",
        "cd .. && rm -rf project",
        "cd $X && rm -rf a",
        "cd && rm -rf a",
        "ls | xargs rm -rf .",
        "rm -rf 'a",
    ],
)
def test_a_removal_of_a_critical_folder_asks(chat: Chat, fake: Path, cmd: str) -> None:
    """Check that the sandbox does not wave through a removal of the chat's folder or a folder above it."""
    assert not runs_in_sandbox(chat.runner, {"cmd": cmd.replace("{folder}", str(chat.folder))})


@on_mac
@pytest.mark.parametrize(
    "cmd",
    [
        "rm -rf dist",
        "rm -rf ./dist/*",
        "rm a.txt b.txt",
        "cd frontend && rm -rf .next",
        "rm -rf {folder}/build",
        "rm -f a\ncd ..",
        "echo farm .",
        "npm run build 2>&1 | tail -5",
    ],
)
def test_a_normal_removal_does_not_ask(chat: Chat, fake: Path, cmd: str) -> None:
    """Check that a removal inside the chat's folder runs as any other sandboxed command."""
    assert runs_in_sandbox(chat.runner, {"cmd": cmd.replace("{folder}", str(chat.folder))})


@on_mac
def test_a_removal_uses_the_workdir(chat: Chat, fake: Path) -> None:
    """Check that a relative target counts from the call's own folder."""
    assert runs_in_sandbox(chat.runner, {"cmd": "rm -rf ../a", "workdir": "b"})
    assert not runs_in_sandbox(chat.runner, {"cmd": "rm -rf ..", "workdir": "b"})


def _alive(pid: int) -> bool:
    """Say whether a process runs.

    Args:
        pid: The process id.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@real
def test_stop_ends_the_whole_process_tree(chat: Chat) -> None:
    """Check that a stop ends the command, its child and its background process."""
    asyncio.run(
        chat.tool().acall(
            cmd="sleep 60 & echo $! > bg; /bin/sh -c 'echo $$ > child; sleep 61; true'", yield_time_ms=3000
        )
    )
    pids = [int((chat.folder / name).read_text()) for name in ("bg", "child")]
    assert all(_alive(pid) for pid in pids)
    chat.runner.stop_all("test")
    deadline = time.monotonic() + 10
    while any(_alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not any(_alive(pid) for pid in pids)
