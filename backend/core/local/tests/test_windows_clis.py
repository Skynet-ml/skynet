"""Tests for the chat CLIs on Windows: find them, start them with exact arguments, stop them, refuse the rest."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.local import (
    claude_chrome,
    claude_code,
    cli_login_folders,
    cli_model_route,
    cli_quota,
    cli_sandbox,
    cli_turn_runner,
    codex_cli,
)
from core.local.chat_providers import (
    acp,
    acp_registry,
    claude,
    codex,
    kept_clis,
    muse,
    opencode,
    pi,
    provider_choices,
)
from core.local.chat_providers.base import ChatMode, McpEndpoint, SessionConfig, TurnCompleted
from core.platform_compat import IS_WINDOWS, new_group_kwargs
from core.service_gateway.agents.command_groups import Job, process_alive

_real_windows = pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
# What cmd.exe would change, and a Hebrew text.
_ARGUMENTS = ['a "b" & c %PATH%', "שלום עולם", "", "back\\slash\\"]
_NPM_SHIM = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\fake\cli.js" %*
"""
_NPM_EXE_SHIM = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0
"%dp0%\node_modules\fake\bin\fake.exe"   %*
"""
_PNPM_SHIM = r"""@SETLOCAL
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe"  "%~dp0\node_modules\fake\cli.js" %*
) ELSE (
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node  "%~dp0\node_modules\fake\cli.js" %*
)
"""
# Prints what it got, then starts a child and stays when it is told to.
_FAKE_PYTHON = """
import json, os, subprocess, sys, time
print(json.dumps([sys.argv[1:], os.environ.get("PYTHONUTF8")], ensure_ascii=False), flush=True)
if sys.stdin.readline().strip() == "stay":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], stdout=subprocess.DEVNULL)
    print(child.pid, flush=True)
    time.sleep(300)
"""
# Answers a Claude Code session, and records its command line and what it reads.
_FAKE_CLAUDE = """
import json, os, sys
def tell(**message):
    print(json.dumps(message), flush=True)
def record(value):
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(value) + chr(10))
record(sys.orig_argv)
for line in sys.stdin:
    message = json.loads(line)
    record(message)
    if message["type"] == "control_request":
        answer = {"subtype": "success", "request_id": message["request_id"], "response": {}}
        tell(type="control_response", response=answer)
    elif message["type"] == "user":
        tell(type="system", subtype="init", session_id="sess-1")
        tell(type="result", subtype="success", is_error=False, result="done", session_id="sess-1")
"""
# Lists one model over JSON-RPC, as Codex and as an ACP agent, and stays until it is stopped.
_FAKE_LISTING = """
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "w", encoding="utf-8") as log:
    log.write(os.getcwd())
answers = {
    "initialize": {},
    "model/list": {"data": [{"model": "m1", "displayName": "M1"}]},
    "account/read": {"account": {"type": "apiKey"}},
    "session/new": {"sessionId": "s1", "models": {"availableModels": [{"modelId": "m1", "name": "M1"}]}},
}
for line in sys.stdin:
    message = json.loads(line)
    if "id" in message:
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": answers[message["method"]]}), flush=True)
time.sleep(300)
"""
# CreateProcess takes no longer command line.
_WINDOWS_COMMAND_LINE = 32_767


@pytest.fixture
def windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Simulate Windows in the finder, with the user's folders in the test's folder.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Sets the simulation.

    Returns:
        The folder of the npm commands.
    """
    monkeypatch.setattr(claude_code, "IS_WINDOWS", True)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    npm = tmp_path / "roaming" / "npm"
    npm.mkdir(parents=True)
    return npm


def _install(npm: Path, shim: str = _NPM_SHIM, script: str = "") -> Path:
    """Install the fake CLI as npm does on Windows.

    Args:
        npm: The folder of the npm commands.
        shim: The text of its ``.cmd`` file.
        script: The text of its script.

    Returns:
        The ``.cmd`` file.
    """
    package = npm / "node_modules" / "fake"
    (package / "bin").mkdir(parents=True)
    (package / "cli.js").write_text(script, encoding="utf-8")
    (package / "bin" / "fake.exe").touch()
    file = npm / "fake.cmd"
    file.write_text(shim, encoding="utf-8")
    return file


def test_the_finder_looks_in_the_windows_folders_and_starts_no_shell(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each documented folder counts, a missing CLI gives None, and no login shell runs."""

    def refuse(*_args: Any, **_options: Any) -> None:
        """Fail the test.

        Args:
            _args: The command.
            _options: Its options.
        """
        raise AssertionError("a shell ran")

    monkeypatch.setattr(subprocess, "run", refuse)
    assert claude_code.find_cli("claude") is None
    native = tmp_path / "home" / ".local" / "bin" / "claude.exe"
    native.parent.mkdir(parents=True)
    native.touch()
    assert claude_code.find_cli("claude") == str(native)
    assert str(tmp_path / "local" / "Programs") in claude_code.search_path()
    (windows / "node.exe").touch()
    assert claude_code.find_cli("fake") is None
    _install(windows)
    assert claude_code.find_cli("fake") == str(windows / "fake.cmd")


def test_a_program_in_the_current_folder_is_not_a_cli(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository with its own ``claude.exe`` cannot take the place of the user's CLI."""
    (tmp_path / "claude.exe").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ".")
    assert claude_code.find_cli("claude") is None


@pytest.mark.parametrize("shim", [_NPM_SHIM, _PNPM_SHIM], ids=["npm", "pnpm"])
def test_a_script_shim_gives_node_and_the_script(windows: Path, shim: str) -> None:
    """The command is Node and the package's script, not the ``.cmd`` file."""
    (windows / "node.exe").touch()
    file = _install(windows, shim)
    script = windows / "node_modules" / "fake" / "cli.js"
    assert claude_code.cli_argv(str(file)) == [str(windows / "node.exe"), str(script)]


def test_a_program_shim_gives_the_program(windows: Path) -> None:
    """A package that ships an ``.exe`` starts with no Node."""
    file = _install(windows, _NPM_EXE_SHIM)
    program = str(windows / "node_modules" / "fake" / "bin" / "fake.exe")
    assert claude_code.cli_argv(str(file)) == [program]
    assert claude_code.find_cli("fake") == program


@pytest.mark.parametrize("shim", ["@echo hello %*", _NPM_SHIM.replace("cli.js", "gone.js")], ids=["unknown", "broken"])
def test_an_unknown_shim_never_starts(windows: Path, shim: str) -> None:
    """A batch file with no known target is refused, because ``cmd.exe`` would read the user's text."""
    (windows / "node.exe").touch()
    file = _install(windows, shim)
    with pytest.raises(OSError):
        claude_code.cli_argv(str(file))
    assert claude_code.find_cli("fake") is None


def test_the_cli_environment_has_utf8_and_the_home_folder(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLIs find their data in the Windows home folder, and no secret of Skynet goes along."""
    monkeypatch.setenv("SKYNET_TEST_SECRET", "x")
    for env in (claude_code.claude_env(), codex_cli.codex_env()):
        assert env["PYTHONUTF8"] == "1"
        assert env["USERPROFILE"] == str(tmp_path / "home")
        assert "SKYNET_TEST_SECRET" not in env


@pytest.mark.skipif(IS_WINDOWS, reason="the values of Mac and Linux")
def test_nothing_changes_on_mac_and_linux() -> None:
    """The command is the binary, and the environment gets nothing new."""
    assert claude_code.cli_argv("/x/fake.cmd") == ["/x/fake.cmd"]
    assert claude_code.windows_env() == {}


@pytest.mark.parametrize("cli", ["claude-code", "copilot"])
def test_an_optimization_step_is_refused_before_any_process(
    cli: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user reads why, and no guard, CLI or Unix call starts before the refusal."""

    def refuse(*_args: Any, **_options: Any) -> None:
        """Fail the test.

        Args:
            _args: The call.
            _options: Its options.
        """
        raise AssertionError("something ran before the refusal")

    monkeypatch.setattr(cli_sandbox, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    monkeypatch.setattr(os, "confstr", refuse, raising=False)
    for name in ("_guard", "find_cli"):
        monkeypatch.setattr(cli_turn_runner, name, refuse)
    reply = cli_turn_runner.run_turn(cli, "fake-model", "hi", workdir=tmp_path, tools=True, timeout=5)
    assert "not available on Windows yet" in (reply.error or "")
    assert list(tmp_path.iterdir()) == []
    needs_model = next(iter(cli_turn_runner._NEEDS_MODEL))
    with pytest.raises(ValueError, match="not available on Windows yet"):
        cli_turn_runner.default_model(needs_model)


def test_each_cli_has_its_windows_install_command_and_fx_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """No command needs a Unix shell, and the CLI with no Windows version is not offered."""
    monkeypatch.setattr("core.platform_compat.IS_WINDOWS", True)
    commands = runpy.run_path(provider_choices.__file__)["INSTALL_COMMANDS"]
    assert set(provider_choices.INSTALL_URLS) - set(commands) == {"fx"}
    assert not any("curl" in command or "bash" in command for command in commands.values())


def test_the_claude_task_folder_needs_no_user_number(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Windows has no ``os.getuid``."""
    monkeypatch.setattr(claude, "IS_WINDOWS", True)
    monkeypatch.delattr(os, "getuid", raising=False)
    assert claude._task_output_root({"TEMP": str(tmp_path)}) == tmp_path / "claude"


def test_the_model_slots_need_no_user_number(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The slot folder is in the user's own temporary folder on Windows."""
    monkeypatch.setattr(cli_model_route, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_model_route.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.delattr(os, "getuid", raising=False)
    with cli_model_route._slot("claude-code", lambda: None):
        assert (tmp_path / "skynet-cli-slots").is_dir()


def test_a_login_folder_stays_closed_on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Windows has no open that refuses links on the way, so nothing opens."""
    monkeypatch.setattr(cli_login_folders, "IS_WINDOWS", True)
    with pytest.raises(OSError, match="Windows"):
        cli_login_folders._open_parent(tmp_path, "token")


def test_a_registry_package_is_found_where_npm_puts_it_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The npm prefix itself holds the commands, and a failed install does not count."""
    monkeypatch.setattr(acp_registry, "IS_WINDOWS", True)
    catalog = acp_registry.Catalog.__new__(acp_registry.Catalog)
    catalog.tools_dir = tmp_path
    agent = {"id": "fake", "version": "1.0.0"}
    root = catalog._package_root(agent, "npx")
    package = root / "node_modules" / "fake"
    package.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": "fake", "version": "1.0.0", "bin": {"fake": "cli.js"}}))
    assert catalog._installed_package(agent, "npx", "fake@1.0.0") is None
    assert catalog.installed_versions(agent) == set()
    (root / "fake.cmd").touch()
    assert catalog._installed_package(agent, "npx", "fake@1.0.0") == root / "fake.cmd"
    assert catalog.installed_versions(agent) == {"1.0.0"}


def test_pi_starts_through_its_shim(windows: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The npm install of pi starts as Node with its script."""
    monkeypatch.setattr(pi, "IS_WINDOWS", True)
    monkeypatch.setattr(pi, "_pi_node", lambda: None)
    (windows / "node.exe").touch()
    script = str(windows / "node_modules" / "fake" / "cli.js")
    assert pi._pi_command(str(_install(windows))) == [str(windows / "node.exe"), script]


@pytest.mark.parametrize(
    "simulated", [True, pytest.param(False, marks=[pytest.mark.windows, _real_windows])], ids=["simulated", "windows"]
)
async def test_pi_gets_paths_that_cmd_would_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, simulated: bool
) -> None:
    """A real start of a Pi session keeps ``&`` and ``%`` in its own folder, the session file and the chat's folder."""
    folder = tmp_path / "R&D (a) %PATH% ^ שלום"
    npm = folder / "npm"
    npm.mkdir(parents=True)
    if simulated:
        monkeypatch.setattr(claude_code, "IS_WINDOWS", True)
        monkeypatch.setattr(pi, "IS_WINDOWS", True)
    # Python stands in for Node.
    monkeypatch.setattr(pi, "_pi_node", lambda: None)
    monkeypatch.setattr(claude_code, "_windows_program", lambda _name: sys.executable)
    report = tmp_path / "report.json"
    shim = _install(
        npm,
        script="import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['REPORT']).write_text(json.dumps([sys.argv, os.getcwd()]))\n",
    )
    arguments = ["--session", str(folder / "a & b.jsonl"), "--extension", str(folder / "x&calc.ts")]
    session = pi.PiChatSession(str(shim))
    await session._start(arguments, folder, {**os.environ, "REPORT": str(report)})
    try:
        assert session._proc is not None
        assert await asyncio.wait_for(session._proc.wait(), 60) == 0
        argv, cwd = json.loads(report.read_text())
        assert argv == [str(npm / "node_modules" / "fake" / "cli.js"), *arguments]
        assert Path(cwd).name == folder.name
    finally:
        await session.close()


@pytest.mark.parametrize("resumed", [False, True], ids=["new", "resumed"])
@pytest.mark.parametrize(
    "simulated", [True, pytest.param(False, marks=[pytest.mark.windows, _real_windows])], ids=["simulated", "windows"]
)
async def test_claude_gets_prompts_longer_than_a_windows_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, simulated: bool, resumed: bool
) -> None:
    """Instructions and a message of 60,000 Hebrew characters arrive whole through stdin."""
    if simulated:
        monkeypatch.setattr(claude_code, "IS_WINDOWS", True)
        monkeypatch.setattr(claude, "IS_WINDOWS", True)
    # Python stands in for Node.
    monkeypatch.setattr(claude_code, "_windows_program", lambda _name: sys.executable)
    npm = tmp_path / "npm"
    npm.mkdir()
    shim = _install(npm, script=_FAKE_CLAUDE)
    log = tmp_path / "log.jsonl"
    environment = {
        **os.environ,
        **claude_code.windows_env(),
        "FAKE_LOG": str(log),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "config"),
    }
    monkeypatch.setattr(claude, "find_claude", lambda: str(shim))
    monkeypatch.setattr(claude, "claude_env", lambda: environment)
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", tmp_path / "managed")
    if resumed:
        project = tmp_path / "config" / "projects" / claude.project_folder_name(tmp_path)
        project.mkdir(parents=True)
        row = {"type": "user", "uuid": "u1", "sessionId": "sess-1", "message": {"role": "user", "content": "hi"}}
        (project / "sess-1.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    instructions, prompt = ("שלום עולם " * 6_000, "מה נשמע? " * 6_667)
    assert min(len(instructions), len(prompt)) >= 60_000
    config = SessionConfig(
        model="claude-opus-5-5",
        cwd=tmp_path,
        mode=ChatMode.SUPERVISED,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="test"),
        system_prompt=instructions,
        resume_id="sess-1" if resumed else None,
    )
    session = claude.PROVIDER.create()
    try:
        events = [event async for event in session.run_turn(config, prompt)]
    finally:
        await session.close()
    [done] = [event for event in events if isinstance(event, TurnCompleted)]
    assert (done.stop_reason, done.error) == ("end_turn", None)
    argv, *messages = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(subprocess.list2cmdline(argv)) < _WINDOWS_COMMAND_LINE
    assert "--append-system-prompt" not in argv
    assert ("--resume" in argv) is resumed
    [initialize] = [row["request"] for row in messages if row.get("request", {}).get("subtype") == "initialize"]
    assert initialize["appendSystemPrompt"] == instructions
    [user] = [row for row in messages if row["type"] == "user"]
    assert prompt.strip() in json.dumps(user, ensure_ascii=False)


@pytest.mark.parametrize("session_class", [codex.CodexChatSession, acp.AcpChatProvider], ids=["codex", "acp"])
@pytest.mark.parametrize(
    "simulated", [True, pytest.param(False, marks=[pytest.mark.windows, _real_windows])], ids=["simulated", "windows"]
)
async def test_a_listing_gives_the_models_and_leaves_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, simulated: bool, session_class: Any
) -> None:
    """Windows removes no folder that a live CLI works in, and that error must not lose the models."""
    if simulated:
        monkeypatch.setattr(claude_code, "IS_WINDOWS", True)
    # Python stands in for Node. The one of a Windows venv starts a second process, which can outlive it for a moment.
    monkeypatch.setattr(claude_code, "_windows_program", lambda _name: getattr(sys, "_base_executable", sys.executable))
    npm = tmp_path / "npm"
    npm.mkdir()
    log = tmp_path / "folder.txt"
    environment = {**os.environ, **claude_code.windows_env(), "FAKE_LOG": str(log)}
    monkeypatch.setattr(codex, "codex_env", lambda: environment)
    monkeypatch.setattr(acp.AcpChatProvider, "launch_env", lambda _self: environment)
    models = await session_class(str(_install(npm, script=_FAKE_LISTING))).list_models()
    assert [(model.id, model.label) for model in models] == [("m1", "M1")]
    folder = Path(log.read_text(encoding="utf-8"))
    assert folder.name.startswith("skynet-")
    assert not os.access(folder, os.F_OK)


@pytest.mark.parametrize(
    ("session_class", "listing"),
    [
        (codex.CodexChatSession, "list_models"),
        (codex.CodexChatSession, "list_hooks"),
        (pi.PiChatSession, "list_models"),
        (opencode.OpenCodeSession, "list_models"),
        (muse.MuseChatSession, "list_models"),
        (acp.AcpChatProvider, "list_models"),
    ],
)
async def test_a_listing_stops_the_cli_before_its_folder_goes(
    monkeypatch: pytest.MonkeyPatch, session_class: Any, listing: str
) -> None:
    """The folder of each listing is still there at the stop, also when the start fails."""
    folders: list[Path] = []
    there_at_stop: list[bool] = []

    async def start(_self: Any, *args: Any) -> None:
        """Record the CLI's folder and fail.

        Args:
            _self: The session.
            args: The arguments of the start, with the folder.

        Raises:
            OSError: Always, so that no process starts.
        """
        folders.extend(arg for arg in args if isinstance(arg, Path))
        raise OSError("no start")

    async def close(_self: Any) -> None:
        """Record whether the folder is there.

        Args:
            _self: The session.
        """
        there_at_stop.append(os.access(folders[0], os.F_OK))

    monkeypatch.setattr(session_class, "_start", start)
    monkeypatch.setattr(session_class, "close", close)
    if listing == "list_hooks":
        with pytest.raises(OSError, match="no start"):
            await session_class().list_hooks(Path("project"), {})
    else:
        assert await session_class().list_models() == []
    assert there_at_stop == [True]
    assert not os.access(folders[0], os.F_OK)


class _KilledCli:
    """A kept CLI's process that a simulated kill ends."""

    pid = 4242
    returncode: int | None = None


def _kept_entry(monkeypatch: pytest.MonkeyPatch) -> tuple[kept_clis.KeptCli, list[tuple[str, bool]]]:
    """Keep one CLI on a simulated Windows whose kill records itself.

    Args:
        monkeypatch: Sets the simulation.

    Returns:
        The entry, and each step with whether it ran on this thread.
    """
    steps: list[tuple[str, bool]] = []
    here = threading.get_ident()

    def step(name: str) -> None:
        """Record a step.

        Args:
            name: The step.
        """
        steps.append((name, threading.get_ident() == here))

    monkeypatch.setattr(kept_clis, "IS_WINDOWS", True)
    monkeypatch.setattr(kept_clis, "kill_tree", lambda _process: step("kill"))
    entry = kept_clis.KeptCli(
        provider_id="claude-code",
        proc=_KilledCli(),  # ty: ignore[invalid-argument-type]
        loop=asyncio.get_running_loop(),
        tmpdir=SimpleNamespace(cleanup=lambda: step("folder")),  # ty: ignore[invalid-argument-type]
    )
    monkeypatch.setattr(kept_clis, "kept", type(kept_clis.kept)({"sess-1": entry}))
    monkeypatch.setattr(kept_clis, "spare_stops", {})
    return entry, steps


@pytest.mark.parametrize("stop", [kept_clis.stop_provider, kept_clis.retire_provider])
async def test_a_stop_of_all_clis_does_not_hold_the_event_loop_on_windows(
    monkeypatch: pytest.MonkeyPatch, stop: Any
) -> None:
    """``taskkill`` runs in a thread, the folder goes after it, and the stop waits for both."""
    _entry, steps = _kept_entry(monkeypatch)
    await stop("claude-code")
    assert steps == [("kill", False), ("folder", False)]


async def test_a_quit_kills_the_clis_before_it_returns_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backend can end right after the quit, so no kill is left to a thread."""
    _entry, steps = _kept_entry(monkeypatch)
    kept_clis.quit_all()
    assert steps == [("kill", True), ("folder", True)]


async def test_a_stop_ends_only_the_job_of_its_own_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two recorded CLIs had the same pid, and one that was never recorded has it too."""

    class Ended:
        """A CLI that ended."""

        pid, returncode = 4242, 1

        async def wait(self) -> int:
            """Give the exit code.

            Returns:
                The code.
            """
            return self.returncode

    jobs = [Job(101), Job(102)]
    left = list(jobs)
    ended: list[Job | None] = []
    monkeypatch.setattr(kept_clis, "IS_WINDOWS", True)
    monkeypatch.setattr(kept_clis, "kill_tree", lambda _process: None)
    monkeypatch.setattr(kept_clis, "remember", lambda _pid: left.pop(0))
    monkeypatch.setattr(kept_clis, "forget", lambda _pid: None)
    monkeypatch.setattr(kept_clis, "end_session_processes", lambda _pid, *, leader_reaped, job: ended.append(job))
    first, second, unrecorded = Ended(), Ended(), Ended()
    kept_clis.record_cli(first)  # ty: ignore[invalid-argument-type]
    kept_clis.record_cli(second)  # ty: ignore[invalid-argument-type]
    for process in (first, unrecorded, second):
        await kept_clis.stop_cli(process, 1)  # ty: ignore[invalid-argument-type]
    assert ended == jobs


async def test_an_old_spare_does_not_hold_the_event_loop_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A spare at its time limit is killed in a thread, and its folder goes after the process."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(300)", **new_group_kwargs()
    )
    home = tempfile.TemporaryDirectory(dir=tmp_path)
    threads: list[int] = []
    folder_at_kill: list[bool] = []

    def kill(_process: Any) -> None:
        """End the process and record the thread and the folder.

        Args:
            _process: The spare's process.
        """
        threads.append(threading.get_ident())
        folder_at_kill.append(Path(home.name).exists())
        process.kill()

    for module in (claude, kept_clis):
        monkeypatch.setattr(module, "IS_WINDOWS", True)
        monkeypatch.setattr(module, "kill_tree", kill)
    spare = claude._Spare(key=(), proc=process, home=home, loop=asyncio.get_running_loop(), born=0.0)
    monkeypatch.setattr(claude, "_spare", spare)
    claude._expire_spare(spare)
    assert claude._spare is None
    await asyncio.gather(*kept_clis.closing)
    assert process.returncode is not None
    assert folder_at_kill == [True]
    assert threading.get_ident() not in threads
    assert not os.access(home.name, os.F_OK)


def test_a_node_shim_does_not_lead_back_to_itself(windows: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``node.cmd`` from npm is no Node, so a CLI beside it finds the real one or is refused."""
    _install(windows)
    (windows / "node.cmd").write_text(_NPM_SHIM, encoding="utf-8")
    monkeypatch.setenv("PATH", str(windows))
    with pytest.raises(OSError, match=r"needs Node\.js"):
        claude_code.cli_argv(str(windows / "fake.cmd"))


def test_pi_runs_no_node_from_a_relative_folder_on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A relative folder of the search path can be a repository."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "node.exe").touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pi, "IS_WINDOWS", True)
    monkeypatch.setattr(pi, "_NODE_FOLDERS", ())
    monkeypatch.setattr(pi, "_found_node", {})
    monkeypatch.setattr(pi, "_node_version", lambda _node: (24, 0, 0))
    monkeypatch.setattr(pi, "search_path", lambda: "bin")
    assert pi._pi_node() is None
    monkeypatch.setattr(pi, "search_path", lambda: str(tmp_path / "bin"))
    assert pi._pi_node() == str(tmp_path / "bin" / "node.exe")


def test_claude_gets_the_git_bash_of_the_user(windows: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code needs Git Bash on Windows, and the user can have it outside the usual folder."""
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", r"D:\Git\bin\bash.exe")
    assert claude_code.claude_env()["CLAUDE_CODE_GIT_BASH_PATH"] == r"D:\Git\bin\bash.exe"
    monkeypatch.setattr(claude_code, "IS_WINDOWS", False)
    assert "CLAUDE_CODE_GIT_BASH_PATH" not in claude_code.claude_env()


def test_the_chrome_extension_is_found_in_the_windows_profile(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser folders are under ``%LOCALAPPDATA%`` there."""
    monkeypatch.setattr(claude_chrome, "IS_WINDOWS", True)
    assert not claude_chrome.extension_installed()
    profile = tmp_path / "local" / "Google" / "Chrome" / "User Data" / "Default"
    (profile / "Extensions" / claude_chrome._EXTENSION_ID).mkdir(parents=True)
    assert claude_chrome.extension_installed()


async def _start(npm: Path, monkeypatch: pytest.MonkeyPatch) -> asyncio.subprocess.Process:
    """Start the fake CLI as a provider does. Python stands in for Node.

    Args:
        npm: The folder of the npm commands.
        monkeypatch: Gives Python in place of Node.

    Returns:
        The process, in its own group.
    """
    find = claude_code._windows_program
    monkeypatch.setattr(claude_code, "_windows_program", lambda name: sys.executable if name == "node" else find(name))
    _install(npm, script=_FAKE_PYTHON)
    binary = claude_code.find_cli("fake")
    assert binary is not None
    assert binary.endswith("fake.cmd")
    return await asyncio.create_subprocess_exec(
        *claude_code.cli_argv(binary),
        *_ARGUMENTS,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, **claude_code.windows_env()},
        **new_group_kwargs(),
    )


@pytest.mark.windows
@_real_windows
async def test_a_cmd_cli_gets_exact_arguments_and_stops_with_its_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quotes, ``&``, ``%PATH%`` and Hebrew arrive unchanged; a stop leaves no process."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    (tmp_path / "npm").mkdir()
    proc = await _start(tmp_path / "npm", monkeypatch)
    assert proc.stdin is not None
    assert proc.stdout is not None
    got, utf8 = json.loads((await proc.stdout.readline()).decode("utf-8"))
    assert got == _ARGUMENTS
    assert utf8 == "1"
    proc.stdin.write(b"stay\n")
    await proc.stdin.drain()
    child = int(await proc.stdout.readline())
    assert process_alive(child)
    await kept_clis.stop_cli(proc, 5)
    assert proc.returncode is not None
    for _ in range(200):
        if not process_alive(child):
            break
        await asyncio.sleep(0.05)
    assert not process_alive(child)


@pytest.mark.windows
@_real_windows
@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_real_node_gets_exact_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same with the real Node behind the shim."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    (tmp_path / "npm").mkdir()
    file = _install(tmp_path / "npm", script="console.log(JSON.stringify(process.argv.slice(2)))")
    done = subprocess.run(
        [*claude_code.cli_argv(str(file)), *_ARGUMENTS], capture_output=True, encoding="utf-8", check=True, timeout=60
    )
    assert json.loads(done.stdout) == _ARGUMENTS


@pytest.mark.windows
@_real_windows
def test_a_folder_link_needs_no_special_right(tmp_path: Path) -> None:
    """The Antigravity profile links the user's folders with junctions, and a second pass keeps them."""
    antigravity = importlib.import_module("core.local.chat_providers.antigravity")
    source, target = tmp_path / "source", tmp_path / "profile" / "target"
    source.mkdir()
    (source / "file").write_text("mine")
    for _ in range(2):
        antigravity._link(source, target, True)
        assert (target / "file").read_text() == "mine"
        assert antigravity._link_target(target) == source
    shutil.rmtree(source)
    antigravity._link(source, target, True)
    assert not os.path.lexists(target)


def test_a_sign_out_marks_the_read_that_it_stops() -> None:
    """A killed process has exit code 1 on Windows, so the code alone cannot tell a stop from a failure."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], text=True, **new_group_kwargs())
    key = cli_quota._account_key("claude-code", "work")
    cli_quota._account_processes[key] = {process}
    try:
        cli_quota._forget_account("claude-code", "work")
        process.wait(30)
        assert process in cli_quota._stopped_reads
    finally:
        cli_quota._account_processes.pop(key)
        process.kill()
