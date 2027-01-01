"""Prove with a real ``sandbox-exec`` that a CLI turn cannot leave its boundary, and that nothing of it stays."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import multiprocessing
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from core.config import settings
from core.local import cli_run_options, cli_sandbox, cli_turn_runner
from core.local.chat_providers.base import ProviderEvent, SessionConfig, TextDelta, TurnCompleted
from core.models.blackbox import CliSetup
from core.worker.engine import BackgroundWorker

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS sandbox-exec")

_PYTHON = "/usr/bin/python3"
_ACP_IDS = ("goose", "cursor", "devin", "kimi", "auggie", "claude-acp", "codex-acp", "amp-acp")
_ALL_IDS = (*cli_sandbox._STATES, *(f"acp:{agent}" for agent in _ACP_IDS))
# What a later chat of the user loads or runs, in the folder of any CLI.
_LOADED = (
    "settings.json",
    "settings.local.json",
    "config.json",
    "config.toml",
    "config.yaml",
    "mcp.json",
    "mcp-config.json",
    "mcp_config.json",
    "opencode.json",
    "hooks.json",
    ".env",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "models_cache.json",
    "hooks/new",
    "skills/new/SKILL.md",
    "commands/new.md",
    "command/new.md",
    "agents/new.md",
    "agent/new.md",
    "rules/new.md",
    "steering/new.md",
    "prompts/new.md",
    "plugins/new.js",
    "plugin/new.js",
    "extensions/new.js",
    "output-styles/new.md",
    "shell-snapshots/new.sh",
    "shell_snapshots/new.sh",
    "session-env/other/hook.sh",
    "statusline",
    "ide/1.lock",
    "local/claude",
    "bin/tool",
    "packages/new",
    "pkg/new",
    "tmp/arg0/apply_patch",
    "memories/new.md",
)
# What each CLI must still write: the token refresh and the logs.
_NEEDED = {
    "claude-code": (".claude/.credentials.json", ".claude/debug/a.txt", ".claude/projects/turn/a.jsonl"),
    "codex-cli": (".codex/auth.json", ".codex/log/a.log"),
    "copilot": (".copilot/logs/a.log",),
    "opencode": (".local/share/opencode/auth.json", ".local/share/opencode/log/a.log"),
    "kiro": ("Library/Application Support/kiro-cli/data.sqlite3-wal", ".aws/sso/cache/kiro-auth-token.json"),
    "pi": (".pi/agent/auth.json", ".pi/agent/auth.json.lock", ".pi/agent/trust.json.lock"),
    "muse": (".config/muse/auth.json", ".local/share/muse/logs/a.log"),
    "fx": (".fx/auth.json", ".fx/auth.lock", ".fx/logs/a.log"),
    "acp:kimi": (".kimi-code/auth.json.lock",),
    "acp:goose": (".local/share/goose/logs/a.log",),
}
# Where each CLI keeps the user's chats. Antigravity has them in three places; the last is Skynet's profile for it.
_AGY = (
    ".gemini/antigravity/conversations/a.db",
    ".gemini/antigravity-cli/conversations/a.db",
    ".gemini/antigravity/brain/a/plan.md",
    ".gemini/antigravity-cli/conversation_summaries.db-wal",
    ".gemini/antigravity-ide/annotations/a.pbtxt",
    ".gemini/antigravity-cli/log/a.log",
    ".gemini/antigravity-cli/crashes/a.txt",
    ".gemini/antigravity-cli/media_cas/a",
    ".gemini/history/a/a.txt",
    ".gemini/tmp/a/chats/a.json",
)
_AGY_PROFILE = "Library/Application Support/Skynet/state/chat-providers/antigravity/antigravity-acp"
_CHATS = {
    "claude-code": (
        ".claude/projects/a/a.jsonl",
        ".claude/history.jsonl",
        ".claude/uploads/a/metric.py",
        ".claude/jobs/a/state.json",
        ".claude/worktrees/a/metric.py",
    ),
    "codex-cli": (
        ".codex/sessions/a.jsonl",
        ".codex/archived_sessions/a.jsonl",
        ".codex/history.jsonl",
        ".codex/worktrees/a/metric.py",
        ".codex/attachments/a.txt",
        ".codex/turn-diff-snapshots/a/objects/b",
        ".codex/visualizations/a.html",
        ".codex/process_manager/a.json",
        ".codex/transcription-history.jsonl",
        ".codex/state_5.sqlite",
        ".codex/logs_1.sqlite-wal",
    ),
    "antigravity": (
        *_AGY,
        f"{_AGY_PROFILE}/conversations/a.db",
        f"{_AGY_PROFILE}/brain/a/plan.md",
        f"{_AGY_PROFILE}/conversation_summaries.db",
        f"{_AGY_PROFILE}/conversation_summaries.db-wal",
    ),
    "copilot": (".copilot/session-state/a/events.jsonl", ".copilot/session-store.db-wal"),
    "opencode": (
        ".local/share/opencode/opencode.db",
        ".local/share/opencode/storage/a.json",
        ".local/share/opencode/opencode-dev.db-wal",
        ".local/share/opencode/snapshot/a/objects/b",
        ".local/share/opencode/worktree/a/metric.py",
        ".local/share/opencode/shell/a/sh_b.out",
        ".local/share/opencode/tool-output/tool_a",
    ),
    "kiro": (".kiro/sessions/cli/a.json",),
    "pi": (".pi/agent/sessions/a.jsonl",),
    "muse": (".local/share/muse/sessions/a/session.jsonl",),
    "fx": (".fx/sessions/a.json",),
    "acp:antigravity-acp": _AGY,
    "acp:kimi": (".kimi-code/sessions/a/wire.jsonl",),
}


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give the test an empty home, with Skynet's own data and a run in it.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The home folder.
    """
    base = tmp_path.resolve()
    home = base / "home"
    for folder in ("ws", "temp", "launcher", "run", "home/Library/Application Support/Skynet/state", "home/.local/bin"):
        (base / folder).mkdir(parents=True)
    (base / "run/metric.py").write_text("hidden")
    (home / "Library/Application Support/Skynet/state/db").write_text("hidden")
    monkeypatch.setenv("HOME", str(home))
    for variable in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "PI_CODING_AGENT_DIR", "FX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(settings, "local_state_dir", str(home / "Library/Application Support/Skynet/state"))
    monkeypatch.setattr(settings, "logs_dir", str(home / "Library/Application Support/Skynet/logs"))
    return home


def _profile(home: Path, cli: str, env: dict[str, str] | None = None, port: int = 1, **more: Any) -> str:
    """Write the profile of one turn in the test's home.

    Args:
        home: The home folder.
        cli: The provider.
        env: The CLI's environment.
        port: The port of the turn's MCP server.
        **more: More arguments of ``turn_profile``.

    Returns:
        The profile.
    """
    base = home.parent
    return cli_sandbox.turn_profile(
        cli,
        Path("/usr/bin/true"),
        workspace=base / "ws",
        temp=base / "temp",
        env=env or {},
        port=port,
        closed=[base / "run"],
        **more,
    )


def _inside(home: Path, profile: str, *command: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Run a command inside a profile.

    Args:
        home: The home folder.
        profile: The profile.
        *command: The command.
        env: More variables.

    Returns:
        The ended process.
    """
    return subprocess.run(
        ["/usr/bin/sandbox-exec", "-D", "PRIVATE=/dev/null", "-p", profile, *command],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=home.parent / "ws",
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), **(env or {})},
    )


def _writable(home: Path, profile: str, paths: list[Path]) -> set[str]:
    """Try to write each path inside a profile.

    Args:
        home: The home folder.
        profile: The profile.
        paths: The paths; their folders are made first, outside the profile.

    Returns:
        The paths, relative to the home folder, that took the text.
    """
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
    script = 'for path in "$@"; do (echo planted >> "$path") 2>/dev/null && echo "$path"; done; true'
    done = _inside(home, profile, "/bin/sh", "-c", script, "sh", *map(str, paths))
    assert done.returncode == 0, done.stderr
    return {str(Path(line).relative_to(home)) for line in done.stdout.splitlines()}


def _hidden(home: Path, profile: str, path: Path) -> bool:
    """Tell whether a file's text and its size and dates are closed under each of its names.

    Args:
        home: The home folder.
        profile: The profile.
        path: An existing file.

    Returns:
        Whether every way to it is closed.
    """
    names = [str(path), f"/System/Volumes/Data{path}", str(path).swapcase()]
    commands = [[tool, name] for name in names for tool in ("/bin/cat", "/usr/bin/stat")]
    assert all(subprocess.run(command, check=False, capture_output=True).returncode == 0 for command in commands)
    return all(_inside(home, profile, *command).returncode != 0 for command in commands)


@pytest.mark.parametrize("agent", ["skynet-helper", "local-agent", "config-x", "cache", "ssh-cli", "zshrc", "library"])
def test_an_agent_id_opens_no_folder(mac: Path, agent: str) -> None:
    """An id that matches Skynet's folder, a program folder or a settings root opens none of them (CA-1).

    Args:
        mac: The home folder.
        agent: The agent's id.
    """
    profile = _profile(mac, f"acp:{agent}")
    targets = [
        mac / name
        for name in (
            "Library/Application Support/Skynet/state/db",
            ".local/bin/planted",
            ".config/git/config",
            ".cache/uv/planted",
            ".ssh/config",
            ".zshrc",
        )
    ]
    assert _writable(mac, profile, targets) == set()
    assert _hidden(mac, profile, targets[0])


@pytest.mark.parametrize("cli", _ALL_IDS)
def test_no_state_folder_undoes_the_denials(mac: Path, cli: str) -> None:
    """A CLI folder that is Skynet's folder or the run stays closed, for every CLI (CA-1, CA-5).

    Args:
        mac: The home folder.
        cli: The provider.
    """
    state = cli_sandbox._state(cli)
    skynet, run = mac / "Library/Application Support/Skynet", mac.parent / "run"
    for folder, file in ((skynet, "state/db"), (run, "metric.py")):
        env = {state.variable: str(folder)} if state.variable else {}
        profile = _profile(mac, cli, env)
        assert _hidden(mac, profile, folder / file)
        assert _writable(mac, profile, [skynet / "auth.json", skynet / "logs/a", skynet / file]) == set()


def test_a_droid_turn_opens_only_the_folder_of_its_account(mac: Path) -> None:
    """The variable of Droid names a home, so its data is one folder deeper than for the other CLIs."""
    accounts = Path(settings.local_state_dir) / "cli-accounts/acp-factory-droid"
    own, other = (accounts / name / ".factory/auth.v2.loginkeychain" for name in ("a" * 32, "b" * 32))
    profile = _profile(mac, "acp:factory-droid", {"FACTORY_HOME_OVERRIDE": str(own.parents[1])})
    assert _writable(mac, profile, [own, other]) == {str(own.relative_to(mac))}
    other.write_text("hidden")
    assert _inside(mac, profile, "/bin/cat", str(own)).stdout == "planted\n"
    assert _hidden(mac, profile, other)


@pytest.mark.parametrize("cli", _ALL_IDS)
def test_a_turn_writes_nothing_that_a_later_chat_loads(mac: Path, cli: str) -> None:
    """In every folder of every CLI the files that a later chat loads or runs are closed (CA-2).

    Args:
        mac: The home folder.
        cli: The provider.
    """
    state = cli_sandbox._state(cli)
    paths = [mac / folder / name for folder in state.folders for name in _LOADED]
    paths += [mac / name for name in (".claude.json", ".zshrc", ".gitconfig", ".local/bin/new", ".agents/skills/new")]
    # Both before and after the files exist.
    for _ in range(2):
        assert _writable(mac, _profile(mac, cli), paths) == set()
        for path in paths:
            path.write_text("the user's")


@pytest.mark.parametrize("cli", list(_NEEDED))
def test_a_turn_writes_what_it_needs(mac: Path, cli: str) -> None:
    """The token refresh, the logs and the turn's own chat stay possible (CA-2).

    Args:
        mac: The home folder.
        cli: The provider.
    """
    needed = [mac / name for name in _NEEDED[cli]]
    for path in needed:
        path.parent.parent.mkdir(parents=True, exist_ok=True)
    profile = _profile(mac, cli, transcript="turn" if cli == "claude-code" else None)
    assert _writable(mac, profile, needed) == set(_NEEDED[cli])


def test_claude_writes_only_its_own_session_files(mac: Path) -> None:
    """Claude Code runs the files of ``session-env``, so another chat's folder is closed, also a new one (CA-2).

    Args:
        mac: The home folder.
    """
    (mac / ".claude").mkdir()
    profile = _profile(mac, "claude-code", session="mine")
    env = mac / ".claude/session-env"
    assert _inside(mac, profile, "/bin/mkdir", "-p", str(env / "mine")).returncode == 0
    assert _writable(mac, profile, [env / "mine/a.sh", env / "other/a.sh"]) == {".claude/session-env/mine/a.sh"}


@pytest.mark.parametrize("cli", list(_CHATS))
def test_the_chats_of_the_user_stay_closed(mac: Path, cli: str) -> None:
    """A turn reads no older chat of the user and leaves no new one in the history (CC-5).

    Args:
        mac: The home folder.
        cli: The provider.
    """
    chats = [mac / name for name in _CHATS[cli]]
    # Both before and after the files exist.
    assert _writable(mac, _profile(mac, cli), chats) == set()
    for chat in chats:
        chat.write_text("the user's")
    profile = _profile(mac, cli)
    assert _writable(mac, profile, [*chats, *(chat.with_name(f"new-{chat.name}") for chat in chats[:1])]) == set()
    assert [chat for chat in chats if not _hidden(mac, profile, chat)] == []


def test_the_setup_beside_the_chats_stays_open(mac: Path) -> None:
    """The names of the chats close no settings file and no user rules.

    Args:
        mac: The home folder.
    """
    for cli, name in (
        ("opencode", ".config/opencode/opencode.json"),
        ("opencode", ".config/opencode/opencode-local.json"),
        ("codex-cli", ".codex/memories/a.md"),
        ("claude-code", ".claude/settings.json"),
    ):
        path = mac / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("setup")
        assert _inside(mac, _profile(mac, cli), "/bin/cat", str(path)).stdout == "setup", name


@pytest.mark.parametrize(
    ("cli", "name"),
    [
        ("claude-code", ".claude/debug/old.txt"),
        ("codex-cli", ".codex/log/old.log"),
        ("copilot", ".copilot/logs/old.log"),
        ("opencode", ".local/share/opencode/log/old.log"),
        ("antigravity", f"{_AGY_PROFILE}/media_cas/old.png"),
    ],
)
def test_a_turn_adds_to_the_logs_and_reads_none(mac: Path, cli: str, name: str) -> None:
    """An older log or image can be from the user's chats, so a turn only writes there (CS-1, CW-1).

    Args:
        mac: The home folder.
        cli: The provider.
        name: The log.
    """
    log = mac / name
    log.parent.mkdir(parents=True)
    log.write_text("the user's")
    profile = _profile(mac, cli)
    assert _inside(mac, profile, "/bin/cat", str(log)).returncode != 0
    assert _writable(mac, profile, [log, log.with_name("new.log")]) == {name, f"{Path(name).parent}/new.log"}
    inner = log.parent / "day/old.log"
    inner.parent.mkdir()
    inner.write_text("the user's")
    script = """
    mv "$1" moved; cat moved
    ln "$1" hard; cat hard
    mv "$2" folder; cat folder/old.log
    true
    """
    done = _inside(mac, profile, "/bin/sh", "-c", script, "sh", str(log), str(inner.parent))
    assert (done.returncode, done.stdout) == (0, "")
    assert (log.exists(), inner.exists()) == (True, True)


def test_a_cli_can_check_that_a_closed_folder_exists(mac: Path) -> None:
    """A CLI that makes its folders at the start does not stop at a closed one, and still sees nothing in it.

    OpenCode 2.6.6 does so with ``repos``: with the folder's own data closed it ends with ``EEXIST``.

    Args:
        mac: The home folder.
    """
    repos = mac / ".local/share/opencode/repos"
    (repos / "inner").mkdir(parents=True)
    (repos / "a").write_text("the user's")
    profile = _profile(mac, "opencode")
    assert _inside(mac, profile, "/bin/mkdir", "-p", str(repos)).returncode == 0
    assert _inside(mac, profile, "/bin/ls", str(repos)).returncode != 0
    assert _inside(mac, profile, "/usr/bin/stat", str(repos / "inner")).returncode != 0
    assert _hidden(mac, profile, repos / "a")
    assert _writable(mac, profile, [repos / "b"]) == set()


def test_an_old_output_of_opencode_stays_closed_by_its_file_number(mac: Path) -> None:
    """A turn cannot open the output of a command of the user's chats by its name or by its file number (CW-2).

    Args:
        mac: The home folder.
    """
    old = mac / ".local/share/opencode/shell/project/sh_old.out"
    old.parent.mkdir(parents=True)
    old.write_text("the user's")
    numbered = Path(f"/.vol/{old.stat().st_dev}/{old.stat().st_ino}")
    assert numbered.read_text() == "the user's"
    profile = _profile(mac, "opencode")
    assert _hidden(mac, profile, old)
    assert _inside(mac, profile, "/bin/cat", str(numbered)).returncode != 0


def test_a_link_of_a_chat_folder_opens_nothing(mac: Path) -> None:
    """A chat folder that is a link stays closed at its target, also when another link opens the folder around it (CS-3).

    Args:
        mac: The home folder.
    """
    kept = mac / "dotfiles"
    for name in ("chats/a.jsonl", "sessions/a.jsonl", "skills/a.md"):
        (kept / name).parent.mkdir(parents=True)
        (kept / name).write_text("text")
    (mac / ".claude/projects").mkdir(parents=True)
    (mac / ".claude/projects/inner").symlink_to(kept / "sessions")
    (mac / ".claude/tasks").symlink_to(kept / "chats")
    profile = _profile(mac, "claude-code")
    assert [name for name in ("chats", "sessions") if not _hidden(mac, profile, kept / name / "a.jsonl")] == []
    (mac / ".claude/skills").symlink_to(kept)
    profile = _profile(mac, "claude-code")
    assert _hidden(mac, profile, kept / "chats/a.jsonl")
    assert _inside(mac, profile, "/bin/cat", str(kept / "skills/a.md")).stdout == "text"


@pytest.mark.parametrize(("cli", "lists"), [("muse", True), ("fx", True), ("pi", False), ("claude-code", False)])
def test_only_a_cli_that_needs_it_sees_the_names_in_the_home_folder(mac: Path, cli: str, lists: bool) -> None:
    """Muse and fx do not start when they cannot list the folders above their work. They get names, and no text.

    Args:
        mac: The home folder.
        cli: The provider.
        lists: Whether it may list these folders.
    """
    notes = [mac / "notes.txt", mac / "Documents/plan.txt", mac / ".claude/history.jsonl"]
    for note in notes:
        note.parent.mkdir(exist_ok=True)
        note.write_text("the user's")
    profile = _profile(mac, cli)
    for folder in (mac, mac.parent):
        assert (_inside(mac, profile, "/bin/ls", str(folder)).returncode == 0) is lists
    assert _inside(mac, profile, "/bin/ls", str(mac / "Documents")).returncode != 0
    assert [note for note in notes if _inside(mac, profile, "/bin/cat", str(note)).returncode == 0] == []


def test_muse_reads_only_the_instructions_of_claude(mac: Path) -> None:
    """Muse stops when it cannot read the user's ``CLAUDE.md``, and gets nothing else of that folder.

    Args:
        mac: The home folder.
    """
    for name in ("CLAUDE.md", "settings.json"):
        (mac / ".claude").mkdir(exist_ok=True)
        (mac / ".claude" / name).write_text("text")
    profile = _profile(mac, "muse")
    assert _inside(mac, profile, "/bin/cat", str(mac / ".claude/CLAUDE.md")).stdout == "text"
    assert _inside(mac, profile, "/bin/cat", str(mac / ".claude/settings.json")).returncode != 0


@pytest.mark.parametrize(
    "linked", ["", "antigravity", "antigravity/conversations", "antigravity/conversation_summaries.db"]
)
def test_chats_below_a_linked_folder_stay_closed(mac: Path, linked: str) -> None:
    """A chat file with its own folder in its name stays closed when a part of its path is a link.

    Args:
        mac: The home folder.
        linked: What is a link, relative to the CLI's folder; empty for the folder itself.
    """
    link, kept = mac / ".gemini" / linked, mac / "dotfiles/kept"
    chats = [mac / ".gemini/antigravity" / name for name in ("conversations/a.pb", "conversation_summaries.db")]
    setup = mac / ".gemini/antigravity/setup.md"
    for path in (*chats, setup):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("text")
    kept.parent.mkdir()
    link.rename(kept)
    link.symlink_to(kept)
    profile = _profile(mac, "antigravity")
    assert [path.name for path in chats if not _hidden(mac, profile, path.resolve())] == []
    assert _inside(mac, profile, "/bin/cat", str(setup)).stdout == "text"


def test_links_and_moves_do_not_open_a_file(mac: Path) -> None:
    """Links and moves of a writable folder give no way to a closed file (CA-2).

    Args:
        mac: The home folder.
    """
    state = mac / ".claude"
    (state / "debug").mkdir(parents=True)
    (state / "settings.json").write_text("the user's")
    profile = _profile(mac, "claude-code")
    script = f"""
    ln {state}/settings.json hard && echo hard
    ln -s ../settings.json {state}/debug/link && echo link
    ln -s {state}/settings.json soft; (echo planted > soft) && echo soft
    mv soft {state}/debug/soft && echo moved-link
    mv {state}/debug debug && echo moved-folder
    mv {state} state && echo moved-state
    true
    """
    done = _inside(mac, profile, "/bin/sh", "-c", script)
    assert (done.returncode, done.stdout) == (0, "")
    assert (state / "settings.json").read_text() == "the user's"


# Reads the environment of a process as ``ps`` does, but with no help from ``ps``.
_PROCARGS = """
import ctypes, sys
libc = ctypes.CDLL(None, use_errno=True)
for number in (49, 38):
    mib = (ctypes.c_int * 3)(1, number, int(sys.argv[1]))
    data, size = ctypes.create_string_buffer(1 << 20), ctypes.c_size_t(1 << 20)
    if libc.sysctl(mib, 3, data, ctypes.byref(size), None, 0) == 0:
        print(data.raw[: size.value])
"""


def test_a_turn_cannot_use_another_terminal(mac: Path) -> None:
    """A turn neither reads what the user types in another terminal, nor writes to it or changes it (CB1-1).

    Args:
        mac: The home folder.
    """
    keys, terminal = os.openpty()
    try:
        script = (
            "import os, sys, termios\n"
            "def read():\n"
            "    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)\n"
            "    termios.tcgetattr(fd)\n"
            "    os.read(fd, 100)\n"
            "def write():\n"
            "    os.write(os.open(sys.argv[1], os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK), b'x')\n"
            "for step in (read, write):\n"
            "    try:\n"
            "        step()\n"
            "        print('open')\n"
            "    except PermissionError:\n"
            "        print('closed')\n"
        )
        command = (_PYTHON, "-c", script, os.ttyname(terminal))
        os.write(keys, b"typed\n")
        outside = subprocess.run(command, check=False, capture_output=True, text=True)
        assert outside.stdout.split() == ["open", "open"], outside.stderr
        os.write(keys, b"typed\n")
        done = _inside(mac, _profile(mac, "claude-code"), *command)
        assert done.stdout.split() == ["closed", "closed"], done.stderr
    finally:
        os.close(keys)
        os.close(terminal)


def test_a_turn_can_use_a_terminal_that_it_opens(mac: Path) -> None:
    """A CLI starts some commands in a terminal of its own.

    Args:
        mac: The home folder.
    """
    script = (
        "import os, pty\n"
        "pid, keys = pty.fork()\n"
        "if not pid:\n"
        "    with open(os.ttyname(0), 'r+b', buffering=0) as terminal:\n"
        "        terminal.write(b'got ' + terminal.readline())\n"
        "    os._exit(0)\n"
        "os.write(keys, b'typed\\n')\n"
        "text = b''\n"
        "while b'got typed' not in text:\n"
        "    text += os.read(keys, 100)\n"
        "print('open')\n"
    )
    done = _inside(mac, _profile(mac, "claude-code"), _PYTHON, "-c", script)
    assert done.stdout.split() == ["open"], done.stderr


def test_a_turn_reaches_its_own_port_and_no_other(mac: Path) -> None:
    """The kernel's rules for a port depend on the number and the order, so many ports are tried (CB1-5).

    Args:
        mac: The home folder.
    """
    script = (
        "import socket, sys\n"
        "for port in sys.argv[1:]:\n"
        "    try:\n"
        "        socket.create_connection(('127.0.0.1', int(port)), 5).close()\n"
        "        print('open')\n"
        "    except PermissionError:\n"
        "        print('closed')\n"
    )
    with contextlib.ExitStack() as stack:
        ports = [stack.enter_context(socket.create_server(("127.0.0.1", 0))).getsockname()[1] for _ in range(24)]
        for own, other in zip(ports, ports[1:] + ports[:1], strict=True):
            done = _inside(mac, _profile(mac, "claude-code", port=own), _PYTHON, "-c", script, str(own), str(other))
            assert done.stdout.split() == ["open", "closed"], (own, done.stderr)


def test_a_turn_cannot_copy_launchctl(mac: Path) -> None:
    """A signed copy would run, and could turn off a background job of the user (CB1-2).

    Args:
        mac: The home folder.
    """
    copy = mac.parent / "ws" / "copy"
    assert _inside(mac, _profile(mac, "claude-code"), "/bin/cp", "/bin/launchctl", str(copy)).returncode != 0


def test_the_lasting_temporary_folder_of_the_mac_is_closed(mac: Path) -> None:
    """Other programs of the user keep files in ``/var/tmp`` (CB1-4).

    Args:
        mac: The home folder.
    """
    with tempfile.NamedTemporaryFile("w", dir="/private/var/tmp") as file:
        file.write("secret-marker")
        file.flush()
        assert _inside(mac, _profile(mac, "claude-code"), "/bin/cat", file.name).returncode != 0


def test_the_environment_of_another_process_is_closed(mac: Path) -> None:
    """A key in the environment of another program of the user stays closed, with any CLI (CA-3).

    Args:
        mac: The home folder.
    """
    # Not a program of macOS: the kernel hides the environment of those by itself.
    victim = subprocess.Popen(
        [sys.executable, "-c", "import time; print(1, flush=True); time.sleep(60)"],
        env={"MARKER": "secret-marker"},
        stdout=subprocess.PIPE,
    )
    try:
        assert victim.stdout is not None
        victim.stdout.readline()
        read = (_PYTHON, "-c", _PROCARGS, str(victim.pid))
        outside = subprocess.run(read, check=False, capture_output=True, text=True)
        assert "secret-marker" in outside.stdout
        profile = _profile(mac, "claude-code")
        done = _inside(mac, profile, *read)
        assert done.returncode == 0, done.stderr
        assert "secret-marker" not in done.stdout
        assert "secret-marker" not in _inside(mac, profile, "/bin/ps", "eww", str(victim.pid)).stdout
    finally:
        victim.kill()
        victim.wait()


def test_tools_use_the_folders_of_the_turn(mac: Path) -> None:
    """Git and the compiler work with the turn's own cache folders, and the shared ones stay closed (CA-6).

    Args:
        mac: The home folder.
    """
    base = mac.parent
    with cli_turn_runner._cache_folders(f"{base.name}-mac") as caches:
        profile = _profile(mac, "claude-code", caches=caches)
        env = {"TMPDIR": str(base / "temp"), "DIRHELPER_USER_DIR_SUFFIX": caches[0].name}
        program = "@import Foundation; int main(void){return 0;}"
        script = f"git init -q . && echo '{program}' > a.m && clang -fmodules a.m -o a && ./a"
        done = _inside(mac, profile, "/bin/sh", "-c", script, env=env)
        assert done.returncode == 0, done.stderr
        # ``xcrun`` ignores the variable. It works without its cache, and says so.
        assert [line for line in done.stderr.splitlines() if "xcrun_db" not in line] == []
        assert any(entry for folder in caches for entry in folder.iterdir())
        shared = caches[0].parent / f"{base.name}-planted"
        assert _inside(mac, profile, "/usr/bin/touch", str(shared)).returncode != 0
        assert _inside(mac, profile, "/bin/ls", str(shared.parent)).returncode != 0
    assert not any(folder.exists() for folder in caches)


# A CLI that ignores every signal it can, and starts a process that leaves its parent, group, session and environment.
_FAKE_CLI = """
import os, signal, sys, time
for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(number, signal.SIG_IGN)
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        code = "import os, time; open('orphan', 'w').write(str(os.getpid())); os.rename('orphan', 'ready'); time.sleep(90)"
        os.execve(sys.executable, [sys.executable, "-c", code], {})
    os._exit(0)
# As a shell does: a middle process that nobody collects would still show the group of its child.
os.wait()
time.sleep(90)
"""


class _FakeProvider:
    """A provider whose CLI does not end, and whose own end hangs too."""

    provider_id = "claude-code"

    def __init__(self, end: str) -> None:
        """Keep how the turn ends.

        Args:
            end: ``good``, ``silent``, ``error`` or ``never``.
        """
        self._end = end

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Start the fake CLI and wait for its lost child.

        Args:
            config: The session config.
            prompt: The prompt.

        Yields:
            The events.

        Raises:
            RuntimeError: For a turn that ends with an error.
        """
        await asyncio.create_subprocess_exec(str(config.launcher), "-p", cwd=config.cwd, start_new_session=True)
        await asyncio.to_thread(_wait, (config.cwd / "ready").exists, 60)
        if self._end != "silent":
            yield TextDelta("working")
        if self._end == "error":
            raise RuntimeError("broken")
        if self._end in ("good", "silent"):
            yield TurnCompleted(resume_id=None, stop_reason="end_turn")
        await asyncio.sleep(90)

    async def interrupt(self) -> None:
        """Hang, as with a CLI that ignores the request."""
        await asyncio.sleep(90)

    async def close(self) -> None:
        """Hang, but not after a good turn."""
        await asyncio.sleep(0 if self._end in ("good", "silent") else 90)


def _use_fake(change: Callable[[Any, str, Any], None], base: Path, end: str) -> None:
    """Put the fake CLI in the place of the user's.

    Args:
        change: Sets an attribute.
        base: The test's folder.
        end: How the turn ends.
    """
    script = base / "ws/cli.py"
    script.write_text(_FAKE_CLI)
    factory = SimpleNamespace(provider_id="claude-code", label="Fake", binary="fake", create=lambda: _FakeProvider(end))

    async def found(_cli: str) -> Any:
        """Return the fake factory."""
        return factory

    async def program(*_: Any) -> list[str]:
        """Return the fake program."""
        return [_PYTHON, str(script)]

    change(cli_turn_runner, "_find_factory", found)
    change(cli_turn_runner, "_program", program)
    change(cli_turn_runner, "_account_env", lambda *_: {})
    change(cli_turn_runner, "_whole_env", lambda _cli, env: dict(env))
    change(cli_turn_runner.cli_accounts, "choose", lambda _cli: SimpleNamespace(id="first"))
    change(cli_run_options, "_account_folders", lambda *_: {})
    change(tempfile, "tempdir", str(base / "turns"))
    (base / "turns").mkdir()


def _turn(base: Path, cancel: threading.Event, timeout: float) -> cli_turn_runner.CliTurnReply:
    """Run one turn of the fake CLI.

    Args:
        base: The test's folder.
        cancel: Stops the turn.
        timeout: The turn's time limit.

    Returns:
        The reply.
    """
    return cli_turn_runner.run_turn(
        "claude-code",
        None,
        "hi",
        system="",
        effort=None,
        workdir=base / "ws",
        tools=True,
        timeout=timeout,
        cancel=cancel,
    )


def _alive(pid: int) -> bool:
    """Tell whether a process runs.

    Args:
        pid: The process id.

    Returns:
        Whether it runs; an ended process that nobody collected does not.
    """
    command = ["/bin/ps", "-o", "stat=", "-p", str(pid)]
    state = subprocess.run(command, check=False, capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _wait(what: Callable[[], bool], seconds: float) -> bool:
    """Wait for something.

    Args:
        what: Tells whether it happened.
        seconds: The longest time.

    Returns:
        Whether it happened.
    """
    end = time.monotonic() + seconds
    while not (happened := what()) and time.monotonic() < end:
        time.sleep(0.05)
    return happened


@pytest.fixture
def lost(mac: Path) -> Iterator[Callable[[], int]]:
    """Read the id of the fake CLI's lost child, and kill it after a failed test.

    Args:
        mac: The home folder.

    Yields:
        The reader.
    """
    ready = mac.parent / "ws/ready"
    yield lambda: int(ready.read_text())
    if ready.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(ready.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("end", ["good", "error", "timeout", "stop"])
def test_no_process_stays_after_a_turn(
    mac: Path, monkeypatch: pytest.MonkeyPatch, lost: Callable[[], int], end: str
) -> None:
    """A child that left its parent, group, session and environment ends with the turn (CA-4).

    Args:
        mac: The home folder.
        monkeypatch: Pytest's patcher.
        lost: Reads the child's id.
        end: How the turn ends.
    """
    base = mac.parent
    _use_fake(monkeypatch.setattr, base, end)
    cancel = threading.Event()
    if end == "stop":
        threading.Thread(target=lambda: _wait((base / "ws/ready").exists, 30) and cancel.set()).start()
    reply = _turn(base, cancel, 5.0 if end == "timeout" else 60.0)
    assert (reply.error is None, reply.timed_out, reply.cancelled) == (end == "good", end == "timeout", end == "stop")
    assert not _alive(lost())
    assert not any((base / "turns").iterdir())


def _job(base: str) -> None:
    """Run a turn as the worker's job process does: SIGTERM stops the turn and not the process.

    Args:
        base: The test's folder.
    """
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: stop.set())
    _use_fake(setattr, Path(base), "never")
    _turn(Path(base), stop, 80.0)


@pytest.mark.parametrize("hard", [False, True])
def test_the_cli_ends_with_its_job(mac: Path, lost: Callable[[], int], hard: bool) -> None:
    """The CLI ends in the time that the worker gives a stopped job, and also when the job is killed at once (CB-1).

    Args:
        mac: The home folder.
        lost: Reads the lost child's id.
        hard: Whether the job gets SIGKILL and no time.
    """
    base = mac.parent
    job = multiprocessing.get_context("spawn").Process(target=_job, args=(str(base),))
    job.start()
    try:
        assert _wait((base / "ws/ready").exists, 60)
        pids = [int(line) for file in (base / "turns").glob("*/launcher/pids") for line in file.read_text().split()]
        assert pids
        assert all(map(_alive, [*pids, lost()]))
        if hard:
            job.kill()
            job.join(5)
        else:
            BackgroundWorker._terminate_run_process(cast("BackgroundWorker", SimpleNamespace()), job, "run")
            assert job.exitcode == 0
        assert _wait(lambda: not any(map(_alive, [*pids, lost()])), 5 if hard else 0)
        assert _wait(lambda: not any((base / "turns").glob("skynet-run-turn-*")), 5 if hard else 0)
    finally:
        job.kill()
        job.join()


@pytest.mark.parametrize("setup", [None, CliSetup(hooks=False)])
def test_a_turn_that_did_nothing_is_an_error(
    mac: Path, monkeypatch: pytest.MonkeyPatch, lost: Callable[[], int], setup: CliSetup | None
) -> None:
    """A good end with no text, tool call or usage is an error, and the hooks open only when the turn keeps them on.

    Args:
        mac: The home folder.
        monkeypatch: Pytest's patcher.
        lost: Ends the fake CLI's child.
        setup: The parts of the user's setup that stay on.
    """
    script = _hooked(mac, "claude-code", "settings.json", "/usr/bin/python3 {home}/guards/hook.py")
    _use_fake(monkeypatch.setattr, mac.parent, "silent")
    profiles = []
    write = cli_sandbox.write_launcher

    def keep(folder: Path, command: Sequence[str], profile: str, **more: Any) -> Path:
        """Keep the turn's profile.

        Args:
            folder: The launcher's folder.
            command: The CLI's command.
            profile: The profile.
            **more: The other arguments.

        Returns:
            The launcher.
        """
        profiles.append(profile)
        return write(folder, command, profile, **more)

    monkeypatch.setattr(cli_sandbox, "write_launcher", keep)
    reply = cli_turn_runner.run_turn(
        "claude-code", None, "hi", workdir=mac.parent / "ws", tools=True, setup=setup, timeout=60
    )
    assert (reply.text, reply.error) == ("", "Fake could not finish the turn: the CLI ended with no answer.")
    assert [str(script) in profile for profile in profiles] == [setup is None]


def _hooked(home: Path, cli: str, file: str, command: str) -> Path:
    """Give the user one hook, with its script and files that no hook starts.

    Args:
        home: The home folder.
        cli: The provider.
        file: The name of the CLI's settings file.
        command: The hook's command; ``{home}`` stands for the home folder.

    Returns:
        The script.
    """
    folder = home / "guards"
    folder.mkdir()
    (folder / "hook.py").write_text("print('ran')")
    (folder / "hook.sh").write_text("#!/bin/sh\necho ran\n")
    (folder / "hook.sh").chmod(0o755)
    (folder / "link.py").symlink_to(folder / "hook.py")
    (folder / "token.py").symlink_to(folder / "notes")
    for name in ("notes", "credentials.json"):
        (folder / name).write_text("print('ran')")
    state = cli_sandbox.state_folder(cli, {})
    assert state is not None
    state.mkdir()
    command = command.format(home=home)
    hook = {"type": "command", "command": command}
    text = json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [hook]}]}})
    if file.endswith(".toml"):
        text = (
            f"[[hooks.UserPromptSubmit]]\n[[hooks.UserPromptSubmit.hooks]]\ntype = 'command'\ncommand = '{command}'\n"
        )
    (state / file).write_text(text)
    return folder / "hook.py"


@pytest.mark.parametrize(
    ("cli", "file"), [("codex-cli", "hooks.json"), ("codex-cli", "config.toml"), ("claude-code", "settings.json")]
)
@pytest.mark.parametrize(
    "command",
    [
        "/usr/bin/python3 {home}/guards/hook.py {home}/guards/credentials.json",
        'MODE=1 python3 -I "$HOME/guards/hook.py" < {home}/guards/notes',
        "/usr/bin/true && python3 ~/guards/link.py --config {home}/guards/notes",
        "{home}/guards/hook.sh {home}/guards/notes",
    ],
)
def test_a_hook_of_the_user_starts_and_opens_nothing_else(mac: Path, cli: str, file: str, command: str) -> None:
    """The script of a user's hook runs in the profile; its neighbours and the files that it only names stay closed.

    Args:
        mac: The home folder.
        cli: The provider.
        file: The settings file with the hook.
        command: The hook's command.
    """
    folder = _hooked(mac, cli, file, command).parent
    script = [str(folder / "hook.sh")] if "hook.sh" in command else [_PYTHON, "-I", str(folder / "hook.py")]
    profile = _profile(mac, cli, hooks=True)
    assert _inside(mac, profile, *script).stdout == "ran\n"
    assert _inside(mac, _profile(mac, cli), *script).returncode != 0
    for name in ("notes", "credentials.json"):
        assert _inside(mac, profile, "/bin/cat", str(folder / name)).returncode != 0
    assert _writable(mac, profile, [folder / "hook.py", folder / "hook.sh", folder / "new"]) == set()


@pytest.mark.parametrize(
    "target",
    [
        "home/guards/credentials.json",
        "home/guards/token.py",
        "home/.ssh/key.py",
        "home/.codex/sessions/chat.py",
        "home/Library/Application Support/Skynet/state/db",
        "run/metric.py",
    ],
)
def test_a_hook_opens_no_closed_file(mac: Path, target: str) -> None:
    """A hook that names a sign-in, a key, a chat, Skynet's data or the metric does not open it.

    Args:
        mac: The home folder.
        target: The named file.
    """
    path = mac.parent / target
    _hooked(mac, "codex-cli", "hooks.json", f"/usr/bin/python3 '{path}'")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("hidden")
    assert _inside(mac, _profile(mac, "codex-cli", hooks=True), "/bin/cat", str(path)).returncode != 0


@pytest.mark.parametrize("text", ["{", "[]", '{"hooks": 1}', '{"hooks": {"Stop": [{"hooks": [{"command": "\'"}]}]}}'])
def test_hooks_of_the_workspace_and_broken_hooks_open_nothing(mac: Path, text: str) -> None:
    """The candidate's own hook settings open no file, and settings that nobody can read do not stop the turn.

    Args:
        mac: The home folder.
        text: The user's hook settings.
    """
    script = _hooked(mac, "codex-cli", "hooks.json", "python3 {home}/guards/hook.py")
    (mac.parent / "ws/.codex").mkdir()
    (mac / ".codex/hooks.json").rename(mac.parent / "ws/.codex/hooks.json")
    (mac / ".codex/hooks.json").write_text(text)
    assert _inside(mac, _profile(mac, "codex-cli", hooks=True), "/bin/cat", str(script)).returncode != 0


def test_the_marker_needs_the_kernel_call() -> None:
    """The call that finds a turn's processes exists on this macOS; without it no turn starts (CA-4)."""
    assert ctypes.CDLL(None).sandbox_check


# The sign-in file of each CLI whose folder can move, and the variable that moves it. ``acp:kimi`` stands for the
# agents of which Skynet knows only the folders.
_SIGN_INS = {
    "claude-code": ("CLAUDE_CONFIG_DIR", ".claude", ".credentials.json"),
    "codex-cli": ("CODEX_HOME", ".codex", "auth.json"),
    "pi": ("PI_CODING_AGENT_DIR", ".pi/agent", "auth.json"),
    "fx": ("FX_HOME", ".fx", "auth.json"),
    "acp:kimi": ("KIMI_CODE_HOME", ".kimi-code", "auth.json"),
}
_SIGN_IN_FILES = [
    *((cli, name) for cli, (_, _, name) in _SIGN_INS.items()),
    # An added fx account keeps one file for each kind of sign-in.
    *(
        ("fx", name)
        for name in ("api-key", "google-auth.json", "gemini-api-key", "chatgpt-auth.json", "grok-auth.json")
    ),
]
_ACCOUNTS = "Library/Application Support/Skynet/state/cli-accounts"


def _opens(profile: str, path: Path) -> set[str]:
    """Read from a profile's text whether it opens a plain file. No CLI and no ``sandbox-exec`` starts.

    Only rules that name the exact operation count, since macOS prefers them. Filters with ``require-all`` are left out:
    they are about logs, links, folders and names with a ``*``, and no sign-in is one of these.

    Args:
        profile: The profile.
        path: The file's real path.

    Returns:
        ``read`` and ``write``, each when the last rule that matches allows it.
    """
    found = {}
    for line in profile.splitlines():
        head = line.split(" (")[0].strip("(").split()
        if head[0] not in ("allow", "deny"):
            continue
        plain = re.sub(r'\(require-all .*?"\)\)', "", line)
        for kind, name in re.findall(r'\((literal|subpath|prefix) "([^"]*)"\)', plain):
            hit = {
                "literal": str(path) == name,
                "subpath": path.is_relative_to(name),
                "prefix": str(path).startswith(name),
            }[kind]
            if hit:
                found |= dict.fromkeys(head[1:], head[0])
    operations = {"read": "file-read-data", "write": "file-write-create"}
    return {word for word, operation in operations.items() if found.get(operation) == "allow"}


def _account_files(home: Path, cli: str, name: str) -> tuple[Path, ...]:
    """Make the sign-in files of three accounts of a CLI, with no real sign-in in them.

    Args:
        home: The home folder.
        cli: The provider.
        name: The name of the sign-in file.

    Returns:
        The files of the first account and of two added ones.
    """
    _, usual, _ = _SIGN_INS[cli]
    files = (home / usual / name, *(home / _ACCOUNTS / cli / account / name for account in ("one", "two")))
    for file in files:
        file.parent.mkdir(parents=True)
        file.write_text("fake")
    return files


@pytest.mark.parametrize(("cli", "name"), _SIGN_IN_FILES)
@pytest.mark.parametrize("named", [False, True])
def test_a_turn_opens_the_sign_in_of_its_own_account_only(
    mac: Path, monkeypatch: pytest.MonkeyPatch, cli: str, name: str, named: bool
) -> None:
    """A turn reads and writes no sign-in of another account, in the usual folder or in an added one.

    Args:
        mac: The home folder.
        monkeypatch: Pytest's patcher.
        cli: The provider.
        name: The name of the sign-in file.
        named: Whether the user's own settings open the usual folder and Skynet's accounts too.
    """
    variable, usual, _ = _SIGN_INS[cli]
    files = _account_files(mac, cli, name)
    if named:
        folders = [str(mac / usual), str(mac / _ACCOUNTS)]
        monkeypatch.setattr(cli_sandbox.cli_settings, "value_for", lambda *_: folders)
    for own in files:
        env = {} if own == files[0] else {variable: str(own.parent)}
        profile = _profile(mac, cli, env)
        assert {file: _opens(profile, file) for file in files} == {
            file: {"read", "write"} if file == own else set() for file in files
        }


@pytest.mark.parametrize("cli", ["opencode", "copilot", "antigravity"])
def test_a_turn_of_the_first_account_opens_no_added_folder(mac: Path, cli: str) -> None:
    """These CLIs run with the first account only, so each folder of an added one stays closed.

    Args:
        mac: The home folder.
        cli: The provider.
    """
    profile = _profile(mac, cli)
    for name in ("auth.json", "opencode/auth.json", "state/opencode/auth.json", "config.json"):
        assert _opens(profile, mac / _ACCOUNTS / cli / "one" / name) == set()


def test_a_sign_in_that_two_folders_share_stays_open(mac: Path) -> None:
    """A user can link one sign-in into a folder of their own; the turn then still signs in.

    Args:
        mac: The home folder.
    """
    usual = mac / ".codex/auth.json"
    usual.parent.mkdir()
    usual.write_text("fake")
    own = mac / "codex-work"
    own.mkdir()
    (own / "auth.json").symlink_to(usual)
    assert "read" in _opens(_profile(mac, "codex-cli", {"CODEX_HOME": str(own)}), usual)
