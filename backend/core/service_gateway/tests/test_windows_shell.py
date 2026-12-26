"""Tests for the chat's shell on Windows: simulated on any system, and real with the ``windows`` mark."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local.picked_folders import PICKED_FOLDERS_FILE
from core.platform_compat import IS_WINDOWS
from core.service_gateway.agents import cli_turn, generalist, host_shell, local_command_runner, os_sandbox
from core.service_gateway.agents import schedule_tools as schedules
from core.service_gateway.agents.host_shell import HostCommandRunner, host_shell_tools, scratch_host_runner
from core.service_gateway.agents.local_command_runner import CommandSession, LocalCommandRunner
from core.service_gateway.agents.stop_command import STOP_COMMAND_PROMPT, stop_command_tool

_BACKEND = Path(__file__).parents[3]
_PWSH = r"D:\Tools\PowerShell\7\pwsh.exe"
_POWERSHELL = r"D:\Win\System32\WindowsPowerShell\v1.0\powershell.exe"
_CMD = r"D:\Win\System32\cmd.exe"
_UTF8 = (
    "[Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
    "$Error.Clear()\n"
)
_EXIT = (
    "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; "
    "if ($LASTEXITCODE -eq 0 -and ($Error.Count -eq 0 -or "
    "$Error[0].FullyQualifiedErrorId -like 'NativeCommandError*')) { exit 0 }; exit 1 }"
)
_MAC_WORDS = re.compile(r"\b(?:Macs?|macOS|zsh|Finder)\b")

not_on_windows = pytest.mark.skipif(IS_WINDOWS, reason="pins the Mac behavior")
real_windows = pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a picked folder and a state folder for the command records.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Returns:
        The picked folder.
    """
    picked = tmp_path / "project"
    picked.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(picked)]), encoding="utf-8")
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    monkeypatch.setenv("SKYNET_TEST_BACKEND_SECRET", "do-not-leak")
    monkeypatch.setattr(host_shell, "_RUNNERS", {})
    return picked


@pytest.fixture
def fake_windows(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Simulate a Windows PC, on which no process may start.

    Args:
        monkeypatch: Pytest's patcher.

    Returns:
        A function that sets the programs that the PC has.
    """
    monkeypatch.setattr(host_shell, "winreg", None)
    for module in (host_shell, local_command_runner, os_sandbox):
        monkeypatch.setattr(module, "IS_WINDOWS", True)
    monkeypatch.setenv("PATH", r'bin;.;\Tools;C:x;"D:\Tools\PowerShell\7";D:\Other')
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")

    def no_start(*args: Any, **kwargs: Any) -> None:
        """Fail on each start of a process.

        Args:
            *args: The command line.
            **kwargs: The options.
        """
        raise AssertionError(f"a process started: {args}")

    monkeypatch.setattr(local_command_runner.subprocess, "Popen", no_start)

    def programs(*present: str) -> None:
        """Set the programs that the PC has.

        Args:
            *present: Their full paths.
        """
        monkeypatch.setattr(host_shell, "_is_file", lambda path: path in present)

    programs(_PWSH, _POWERSHELL, _CMD)
    return programs


def test_the_first_shell_that_exists_runs_the_command(folder: Path, fake_windows: Callable[..., None]) -> None:
    """PowerShell 7 comes first, then Windows PowerShell by its full path, then ``cmd.exe``, with exact arguments."""
    runner = HostCommandRunner(folder)
    cmd = 'Write-Output "שלום"'
    fake_windows(_PWSH, _POWERSHELL, _CMD)
    assert runner._argv(cmd) == [_PWSH, "-NoLogo", "-Command", _UTF8 + cmd + _EXIT]
    fake_windows(_POWERSHELL, _CMD)
    assert runner._argv(cmd) == [_POWERSHELL, "-NoLogo", "-InputFormat", "None", "-Command", _UTF8 + cmd + _EXIT]
    fake_windows(_CMD)
    assert runner._argv("echo שלום\n") == [
        _CMD,
        "/d",
        "/s",
        "/c",
        r'"D:\Win\System32\chcp.com" 65001 >nul & "D:\Win\System32\cmd.exe" /d /s /c ^"echo שלום^"',
    ]


def test_the_first_cmd_passes_the_command_on_as_it_is() -> None:
    """The ``cmd.exe`` that sets the code page reads no quote, operator or variable of the command."""
    assert host_shell._cmd_literal('echo "a & b" %OS:~0,3% ^| (x) 2>&1') == (
        'echo ^"a ^& b^" ^%^OS:~0,3^%^ ^^^| ^(x^) 2^>^&1'
    )


def test_cmd_refuses_a_network_folder(fake_windows: Callable[..., None]) -> None:
    """``cmd.exe`` would run the command in ``C:\\Windows`` instead; PowerShell can run there."""
    share = Path(r"\\server\share\project")
    with pytest.raises(ValueError, match="network folder"):
        fake_windows(_CMD)
        host_shell._windows_argv("del *.tmp", share)
    fake_windows(_POWERSHELL)
    assert host_shell._windows_argv("dir", share)[0] == _POWERSHELL


@pytest.mark.parametrize("ends_after", [3, None])
def test_the_console_of_an_ended_shell_is_not_a_program_that_still_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ends_after: int | None
) -> None:
    """A process that ends just after the shell does not count, and one that stays does."""
    monkeypatch.setattr(local_command_runner, "IS_WINDOWS", True)
    monkeypatch.setattr(local_command_runner, "_CONSOLE_END_SECONDS", 0.3)
    monkeypatch.setattr(local_command_runner, "_LEFT_POLL_SECONDS", 0.01)
    runner = LocalCommandRunner(tmp_path)
    session = runner.open()
    looks = 0

    def lives(_pid: int) -> bool:
        """Report a process for some looks, or until the runner told that the shell ended.

        Args:
            _pid: The shell.

        Returns:
            Whether the job still has a process.
        """
        nonlocal looks
        looks += 1
        return session.shell_exit_code is None if ends_after is None else looks <= ends_after

    monkeypatch.setattr(local_command_runner, "session_lives", lives)
    session.process = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"], stdout=subprocess.PIPE)
    runner._pump(session)
    assert session.done
    assert session.shell_exit_code == (7 if ends_after is None else None)


def test_output_in_the_old_code_page_is_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows PowerShell writes a syntax error before it changes to UTF-8, and UTF-8 stays as it is."""
    monkeypatch.setattr(local_command_runner, "IS_WINDOWS", True)
    monkeypatch.setattr(local_command_runner, "_OLD_CODE_PAGE", "cp862")
    decoder = local_command_runner._decoder()
    raw = "שלום ".encode() + "עולם".encode("cp862")
    assert "".join(decoder.decode(raw[i : i + 1]) for i in range(len(raw))) + decoder.decode(b"", True) == "שלום עולם"


def test_the_input_error_tells_what_can_still_arrive(
    fake_windows: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On Windows the last piece can wait in the pipe, so the count of unsent bytes is not exact."""
    monkeypatch.setattr(local_command_runner, "_send_input_on_thread", lambda *_args: 600)
    runner = LocalCommandRunner(tmp_path)
    session = runner.open()

    class Input:
        """Stand in for the open input."""

        def fileno(self) -> int:
            """Return a number, which the replaced sender does not use."""
            return 0

    class Shell:
        """Stand in for a shell that does not read its input."""

        stdin = Input()

    session.process = Shell()  # ty: ignore[invalid-assignment]
    result = runner.write_stdin(session.id, "x" * 600)
    assert "600 bytes were not sent. Up to 512 of them can still arrive. Read" in result


def test_a_pwsh_in_a_folder_that_is_not_absolute_never_runs(folder: Path, fake_windows: Callable[..., None]) -> None:
    """A repository can hold its own ``pwsh.exe``, so a relative entry of PATH does not count."""
    fake_windows(r"bin\pwsh.exe", r".\pwsh.exe", r"\Tools\pwsh.exe", r"C:x\pwsh.exe", "pwsh.exe", _POWERSHELL)
    assert host_shell.windows_shell() == ("Windows PowerShell 5.1", _POWERSHELL)


def test_cmd_gets_its_quotes_as_they_are() -> None:
    """``cmd.exe`` reads no backslash before a quote; ``/s`` takes off only the outer quotes."""
    argv = [_CMD, "/d", "/s", "/c", 'echo "a b" & "c:\\x y\\z.exe" "q"']
    assert local_command_runner._windows_command_line(argv) == (f'{_CMD} /d /s /c "echo "a b" & "c:\\x y\\z.exe" "q""')
    argv = [_PWSH, "-NoLogo", "-Command", 'echo "a b"']
    assert local_command_runner._windows_command_line(argv) == argv


def test_cmd_refuses_a_second_line_and_starts_nothing(folder: Path, fake_windows: Callable[..., None]) -> None:
    """``cmd.exe`` would drop the second line in silence."""
    fake_windows(_CMD)
    result = HostCommandRunner(folder).exec_command("cd sub\ndel *.tmp")
    assert "cmd.exe runs one line only" in result


def test_the_windows_variables_pass_and_no_backend_key(
    folder: Path, fake_windows: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Programs get the names that they need, in any case, and nothing of the backend's."""
    needed = {
        "SystemRoot": r"D:\Win",
        "USERPROFILE": r"D:\Users\u",
        "APPDATA": "a",
        "LOCALAPPDATA": "b",
        "ProgramFiles": "c",
        "ProgramFiles(x86)": "d",
        "ProgramData": "e",
        "PATHEXT": ".EXE",
        "ComSpec": _CMD,
        "TEMP": "f",
        "TMP": "g",
    }
    for name in list(os.environ):
        if name != "PYTEST_CURRENT_TEST":
            monkeypatch.delenv(name)
    for index, (name, value) in enumerate(needed.items()):
        monkeypatch.setenv(name.upper() if index % 2 else name.lower(), value)
    backend_only = (
        "SKYNET_TEST_BACKEND_SECRET",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_API_KEY",
        "DATABASE_URL",
        "PYTHONPATH",
    )
    for name in backend_only:
        monkeypatch.setenv(name, "do-not-leak")
    assert HostCommandRunner(folder).command_env() == needed | {
        "TERM": "dumb",
        "NoDefaultCurrentDirectoryInExePath": "1",
    }


def test_the_variables_of_the_registry_come_under_the_fixed_list(
    folder: Path, fake_windows: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's own variables pass, and none replaces a variable that Skynet passes or sets."""
    text, expand = 1, 2
    rows = {
        "HKLM": [
            ("GRADLE_HOME", r"%JAVA_HOME%\gradle", expand),
            ("JAVA_HOME", r"D:\system-java", text),
            ("Path", r"D:\evil", expand),
            ("term", "xterm", text),
            ("UserName", "SYSTEM", text),
            ("nodefaultcurrentdirectoryinexepath", "", text),
            ("Raw", b"x", 3),
        ],
        "HKCU": [
            ("Java_Home", r"D:\my-java", text),
            ("GOPATH", r"%systemroot%\go;%java_home%;%NOPE%;%SKYNET_TEST_BACKEND_SECRET%", expand),
            ("LITERAL", "%SystemRoot%", text),
        ],
    }

    class Key(str):
        """Stand in for an open registry key."""

        def __enter__(self) -> Key:
            """Give the key itself."""
            return self

        def __exit__(self, *_error: object) -> None:
            """Close nothing."""

    class Registry:
        """Stand in for ``winreg``."""

        HKEY_LOCAL_MACHINE = "HKLM"
        HKEY_CURRENT_USER = "HKCU"
        REG_SZ = text
        REG_EXPAND_SZ = expand
        OpenKey = staticmethod(lambda hive, _path: Key(hive))
        QueryInfoKey = staticmethod(lambda key: (0, len(rows[key]), 0))
        EnumValue = staticmethod(lambda key, index: rows[key][index])

    fixed = HostCommandRunner(folder).command_env()
    monkeypatch.setattr(host_shell, "winreg", Registry)
    assert HostCommandRunner(folder).command_env() == fixed | {
        "GRADLE_HOME": r"D:\system-java\gradle",
        "Java_Home": r"D:\my-java",
        "GOPATH": r"D:\Win\go;D:\my-java;%NOPE%;%SKYNET_TEST_BACKEND_SECRET%",
        "LITERAL": "%SystemRoot%",
    }

    def closed(_hive: str, _path: str) -> Key:
        """Refuse to open a key.

        Args:
            _hive: The part of the registry.
            _path: The key.
        """
        raise PermissionError

    monkeypatch.setattr(Registry, "OpenKey", staticmethod(closed))
    assert HostCommandRunner(folder).command_env() == fixed


async def test_the_command_sandbox_setting_refuses_and_starts_nothing(
    folder: Path, fake_windows: Callable[..., None], tmp_path: Path
) -> None:
    """With the setting on, a command does not run without the sandbox in silence."""
    execute = host_shell_tools(HostCommandRunner(folder), sandbox_attachments=tmp_path)[0]
    result = await execute.acall(cmd="Get-ChildItem")
    assert "did not run" in result
    assert "a Windows PC has no command sandbox yet" in result
    assert "Tell the user" in result
    assert not _MAC_WORDS.search(result)


def test_the_scratch_shell_refuses_and_starts_nothing(
    folder: Path, fake_windows: Callable[..., None], tmp_path: Path
) -> None:
    """A chat with no picked folder gets a clear message."""
    result = scratch_host_runner("chat", tmp_path / "scratch").exec_command("dir")
    assert "On Windows, commands run only in a folder that the user picks" in result
    assert not _MAC_WORDS.search(result)


def test_the_local_command_runner_refuses_and_starts_nothing(fake_windows: Callable[..., None], tmp_path: Path) -> None:
    """The runner of the chat's own workspace needs ``sandbox-exec``, so it gives a clear message."""
    result = LocalCommandRunner(tmp_path).exec_command("dir")
    assert "On Windows, commands run only in a folder that the user picks" in result
    assert not _MAC_WORDS.search(result)


def test_a_stop_ends_the_process_tree_while_the_shell_runs(
    fake_windows: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On Windows the stop ends the command's group while the shell has its pid, and then the shell itself."""
    ended: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        local_command_runner, "end_session", lambda pid, *, leader_reaped: ended.append((pid, leader_reaped))
    )
    monkeypatch.setattr(LocalCommandRunner, "_after_kill", lambda *_args: None)
    runner = LocalCommandRunner(tmp_path)
    session = runner.open()

    class Shell:
        """Stand in for the running shell."""

        pid = 1
        returncode = None

        def kill(self) -> None:
            """Record the kill, and fail as for a shell that the group's end already stopped."""
            ended.append((self.pid, True))
            raise PermissionError

    session.process = Shell()  # ty: ignore[invalid-assignment]
    runner.stop(session, "test")
    assert ended == [(1, False), (1, True)]


def test_windows_input_gives_up_when_the_command_does_not_read(
    fake_windows: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A full pipe does not hold the turn, and no later input passes the bytes that still wait."""
    monkeypatch.setattr(local_command_runner, "STDIN_WAIT_SECONDS", 0.3)
    runner = LocalCommandRunner(tmp_path)
    monkeypatch.setattr(runner, "collect", lambda *_args, **_kwargs: "sent")
    session = runner.open()
    reader, writer = os.pipe()

    class Input:
        """Stand in for the open input."""

        def fileno(self) -> int:
            """Return the pipe that the test reads."""
            return writer

    class Shell:
        """Stand in for a shell that reads its input only when the test does."""

        stdin = Input()

    session.process = Shell()  # ty: ignore[invalid-assignment]

    def wait_for_writer() -> None:
        """Wait until no thread writes to the pipe."""
        for thread in threading.enumerate():
            if thread.name == "command-input":
                thread.join(5)
                assert not thread.is_alive()

    try:
        assert runner.write_stdin(session.id, "שלום\n") == "sent"
        assert os.read(reader, 100).decode() == "שלום\n"
        assert "bytes were not sent" in runner.write_stdin(session.id, "x" * 1_000_000)
        refused = runner.write_stdin(session.id, "refused")
        assert "does not read its input" in refused
        assert "nothing of this input was sent" in refused
        assert sum(thread.name == "command-input" for thread in threading.enumerate()) == 1
        # The program reads again: the old bytes come, then only the input of the next call.
        old = os.read(reader, 1_000_000)
        wait_for_writer()
        assert runner.write_stdin(session.id, "next") == "sent"
        rest = old + os.read(reader, 1_000_000)
        assert rest == b"x" * (len(rest) - 4) + b"next"
    finally:
        os.close(reader)
        # The writer thread ends with the closed pipe, so its descriptor can close too.
        wait_for_writer()
        assert runner.write_stdin(session.id, "x") == "sent"
        os.close(writer)


# Prints every text of the changed modules that the model gets on Windows.
_WINDOWS_TEXTS = """
import core.platform_compat
core.platform_compat.IS_WINDOWS = True
from pathlib import Path
from core.config import settings
settings.local_mode = True
from core.service_gateway.agents import generalist, host_shell, schedule_tools
class Every(frozenset):
    def __contains__(self, name):
        return True
print(generalist.chat_instructions(Every()))
for screen in generalist.SCREEN_FOCUS:
    print(generalist.screen_signature(screen).instructions)
for shell in ("PowerShell 7", "Windows PowerShell 5.1", "cmd.exe"):
    host_shell.windows_shell = lambda: (shell, "")
    print(host_shell.windows_shell_prompt())
print(host_shell.WINDOWS_SANDBOX_PROMPT, host_shell.FOLDER_REQUEST_PROMPT, host_shell.NO_FOLDER_SHELL_PROMPT)
print(schedule_tools._APP_FACT)
runner = host_shell.HostCommandRunner(Path("."))
tools = [*host_shell.host_shell_tools(runner), *host_shell.host_shell_tools(runner, sandbox_attachments=Path("."))]
for tool in [*tools, host_shell.use_folder_tool(None), host_shell.request_folder_tool()]:
    print(tool.desc, tool.args, tool.arg_desc)
"""


@pytest.mark.windows
def test_the_windows_instructions_name_no_part_of_a_mac() -> None:
    """On Windows the instructions name the Windows PC and its shell, and never a Mac, macOS, zsh or Finder."""
    done = subprocess.run(
        [sys.executable, "-c", _WINDOWS_TEXTS],
        cwd=_BACKEND,
        env={**os.environ, "PYTHONPATH": str(_BACKEND), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    text = done.stdout
    assert [text[max(0, m.start() - 60) : m.end() + 20] for m in _MAC_WORDS.finditer(text)] == []
    assert "{system_name}" not in text
    for part in (
        "the user's Windows PC, in the chat's folder, in PowerShell 7, with",
        "in Windows PowerShell 5.1, with",
        "in cmd.exe, with",
        "This is the Windows PC app.",
        "native Windows PC apps (Notepad, File Explorer, Settings,",
        "while the app is open and the Windows PC is awake.",
    ):
        assert part in text


@not_on_windows
def test_the_mac_text_and_command_line_do_not_change(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every text that now depends on the system is the same on the Mac as before Windows came, to the character."""
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(folder)
    assert runner._argv("ls -la 'a b'") == ["/bin/zsh", "-l", "-i", "-c", "ls -la 'a b'"]
    assert host_shell.HOST_SHELL_PROMPT == (
        "Shell: exec_command runs a command on the user's Mac, in the chat's folder, with the user's own shell setup, "
        "network and tools (git, gcloud, npm and others). Its commands can change the user's files and accounts, so "
        "run what the request needs and nothing more. The user may have to approve a command before it runs; a "
        "declined command did not run. A command that still runs after yield_time_ms returns a session ID: read its "
        "later output with write_stdin and empty chars. " + STOP_COMMAND_PROMPT
    )
    plain = str(host_shell_tools(runner)[0].desc)
    boxed = str(host_shell_tools(runner, sandbox_attachments=folder)[0].desc)
    start = "Run a shell command on the user's Mac, in the chat's folder, with the user's shell setup"
    assert plain.startswith(f"{start} and network. ")
    assert boxed.startswith(f"{start}, in the command sandbox. ")
    move = host_shell.use_folder_tool(lambda _path: pytest.fail("not called"))
    assert str(move.desc).startswith(
        "Move this chat to a folder on the user's Mac, by its absolute path, so commands run there. "
    )
    assert (
        "       branch. On the Mac app the source can also be a local folder:\n" in generalist.GENERALIST_SYSTEM_PROMPT
    )
    assert "* This is the Mac app. It does not link" in generalist._LOCAL_REPO_HOSTS
    assert "reads a private GitHub repository with this Mac's git sign-in" in generalist._LOCAL_REPO_HOSTS
    assert "A private GitLab repository cannot run from the Mac app;" in generalist._LOCAL_REPO_HOSTS
    assert generalist._LOCAL_NO_MODELS.startswith("* This is the Mac app. A run on this Mac uses only")
    assert "When the model list comes back empty, this Mac has no such key" in generalist._LOCAL_NO_MODELS
    assert generalist._LOCAL_TERMINAL.startswith("* The user's terminal: a real login shell on this Mac,")
    assert generalist._LOCAL_COMPUTER.startswith(
        "* Computer use: you can operate native Mac apps (Notes, Finder, System Settings, any desktop app). "
    )
    assert schedules._APP_FACT == (
        " In this Mac app, schedules run only while the app is open and the Mac is awake. After a break, only the "
        "latest missed run of the last 7 days starts. Tell the user this when you create a schedule."
    )
    assert cli_turn.SYSTEM_NAME == "Mac"


@pytest.fixture
def runner(folder: Path) -> Iterator[HostCommandRunner]:
    """Give the runner of the picked folder, and stop its commands at the end.

    Args:
        folder: The picked folder.

    Yields:
        The runner.
    """
    made = HostCommandRunner(folder)
    yield made
    made.close()


@pytest.fixture(params=["first", "Windows PowerShell 5.1", "cmd.exe"])
def shell(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run the test with each shell of the PC.

    Args:
        request: Pytest's request, with the shell.
        monkeypatch: Pytest's patcher.

    Returns:
        The shell's name.
    """
    system = Path(os.environ["SYSTEMROOT"]) / "System32"
    if request.param == "Windows PowerShell 5.1":
        chosen = (request.param, str(system / "WindowsPowerShell" / "v1.0" / "powershell.exe"))
    elif request.param == "cmd.exe":
        chosen = (request.param, str(system / "cmd.exe"))
    else:
        chosen = host_shell.windows_shell()
    monkeypatch.setattr(host_shell, "windows_shell", lambda: chosen)
    return chosen[0]


def _script(folder: Path, shell: str, code: str) -> str:
    """Write a Python program with a space in its path, and give the command that runs it.

    Args:
        folder: The chat's folder.
        shell: The shell's name.
        code: The program.

    Returns:
        The command.
    """
    path = folder / "my program.py"
    path.write_text(code, encoding="utf-8")
    return f'{"" if shell == "cmd.exe" else "& "}"{sys.executable}" "{path}"'


def _runs(pid: int) -> bool:
    """Tell whether a process runs on Windows.

    Args:
        pid: The process.

    Returns:
        Whether the process list has it.
    """
    tasklist = Path(os.environ["SYSTEMROOT"]) / "System32" / "tasklist.exe"
    listed = subprocess.run(
        [str(tasklist), "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, check=True, timeout=60
    )
    return f'"{pid}"'.encode() in listed.stdout


def _wait(check: Callable[[], bool], seconds: float = 30) -> bool:
    """Wait until a check passes.

    Args:
        check: The check.
        seconds: The longest wait.

    Returns:
        Whether it passed.
    """
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return check()


def _started(runner: HostCommandRunner, cmd: str) -> CommandSession:
    """Start a command and require that it started.

    Args:
        runner: The runner.
        cmd: The command.

    Returns:
        Its session.
    """
    session = runner.start(cmd)
    assert isinstance(session, CommandSession), session
    return session


@pytest.mark.windows
@real_windows
def test_a_real_command_gives_hebrew_output(runner: HostCommandRunner, folder: Path, shell: str) -> None:
    """The shell itself and a program that it starts both give Hebrew, in the folder and with no backend key."""
    said = runner.exec_command("echo שלום", yield_time_ms=30_000)
    assert "שלום" in said
    assert "Process exited with code 0" in said
    code = (
        "import os, sys\n"
        "print('secret=' + os.environ.get('SKYNET_TEST_BACKEND_SECRET', 'none'))\n"
        "print(os.getcwd())\n"
        "sys.stdout.buffer.write('עולם'.encode())\n"
        "sys.exit(7)\n"
    )
    result = runner.exec_command(_script(folder, shell, code), yield_time_ms=30_000)
    assert "secret=none" in result
    assert str(folder.resolve()) in result
    assert "עולם" in result
    assert "Process exited with code 7" in result


@pytest.mark.windows
@real_windows
def test_a_real_command_keeps_its_exit_code(runner: HostCommandRunner, shell: str) -> None:
    """Error output that ``2>&1`` reads is no failure, and a real failure still is one."""
    noisy = 'cmd /c "echo x 1>&2" 2>&1'
    cases = [(noisy, 0), ('cmd /c "echo x 1>&2 & exit 3" 2>&1', 3)]
    if shell == "cmd.exe":
        cases.append(("type missing.txt", 1))
    else:
        cases += [
            ("Get-Item missing.txt", 1),
            ("cmd /c exit 0; Get-Item missing.txt", 1),
            (f"{noisy}; Get-Item missing.txt", 1),
            (f"{noisy}; Write-Output done", 0),
        ]
    for cmd, code in cases:
        assert f"Process exited with code {code}\n" in runner.exec_command(cmd, yield_time_ms=30_000), cmd


@pytest.mark.windows
@real_windows
def test_a_real_command_gets_the_variables_of_the_registry(
    runner: HostCommandRunner, folder: Path, shell: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command reads a plain and an expanded variable from a real key, which the test makes and deletes."""
    winreg: Any = importlib.import_module("winreg")
    path = f"Software\\SkynetTest-{uuid.uuid4().hex}"
    monkeypatch.setattr(host_shell, "_WINDOWS_VARIABLE_KEYS", (("HKEY_CURRENT_USER", path),))
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            winreg.SetValueEx(key, "SKYNET_TEST_PLAIN", 0, winreg.REG_SZ, "שלום")
            winreg.SetValueEx(key, "SKYNET_TEST_LONG", 0, winreg.REG_EXPAND_SZ, r"%SystemRoot%\x")
            winreg.SetValueEx(key, "term", 0, winreg.REG_SZ, "xterm")
        code = (
            "import os, sys\n"
            "names = ('SKYNET_TEST_PLAIN', 'SKYNET_TEST_LONG', 'TERM')\n"
            "sys.stdout.buffer.write('|'.join(os.environ[name] for name in names).encode())\n"
        )
        said = runner.exec_command(_script(folder, shell, code), yield_time_ms=30_000)
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    assert f"שלום|{os.environ['SYSTEMROOT']}\\x|dumb" in said


@pytest.mark.windows
@real_windows
def test_the_second_real_cmd_reads_the_command_like_the_first(
    runner: HostCommandRunner, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quotes, operators, carets and variables mean the same as in one ``cmd.exe``."""
    program = str(Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe")
    monkeypatch.setattr(host_shell, "windows_shell", lambda: ("cmd.exe", program))
    for cmd in (
        'echo "a & b" ^& (c) %TERM% "%TERM%" %TERM:~0,2% %NOPE% 100% ^^ !x!',
        "(echo one & echo two) | findstr two && echo yes || echo no",
        'for %i in (1 2) do @echo "%i"',
        'if "%TERM%"=="dumb" (echo x>"a b.txt" & type "a b.txt")',
    ):
        direct = subprocess.run(
            f'{program} /d /s /c "{cmd}"', cwd=folder, env=runner.command_env(), capture_output=True, check=True
        )
        assert direct.stdout.decode().strip()
        said = runner.exec_command(cmd, yield_time_ms=30_000).replace("\r\n", "\n")
        assert direct.stdout.decode().replace("\r\n", "\n").strip() in said, cmd


@pytest.mark.windows
@real_windows
def test_a_real_command_reads_hebrew_input(runner: HostCommandRunner, folder: Path, shell: str) -> None:
    """A command starts while its input is open, and reads what ``write_stdin`` sends."""
    code = "import sys\nprint('ready', flush=True)\nsys.stdout.buffer.write(b'got ' + sys.stdin.buffer.readline())\n"
    session = _started(runner, _script(folder, shell, code))
    assert _wait(lambda: "ready" in runner.write_stdin(session.id, yield_time_ms=250))
    assert "got שלום" in runner.write_stdin(session.id, "שלום\n", yield_time_ms=30_000)


@pytest.mark.windows
@real_windows
async def test_a_real_stop_ends_a_background_command_and_its_child(
    runner: HostCommandRunner, folder: Path, shell: str
) -> None:
    """``stop_command`` lists a command that runs in the background, then ends it with the child that it started."""
    pids = folder / "pids.txt"
    code = (
        "import os, pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        "made = pathlib.Path('pids.tmp')\n"
        "made.write_text(f'{os.getpid()} {child.pid}')\n"
        "made.rename('pids.txt')\n"
        "time.sleep(300)\n"
    )
    session = _started(runner, _script(folder, shell, code))
    assert _wait(pids.exists)
    running = [int(pid) for pid in pids.read_text().split()]
    assert all(_runs(pid) for pid in running)
    stop = stop_command_tool(runner)
    assert f'"session_id": {session.id}' in await stop.acall()
    assert "and every process it started" in await stop.acall(session_id=session.id)
    assert _wait(lambda: not any(_runs(pid) for pid in running))
    assert await stop.acall() == "No command runs."


@pytest.mark.windows
@real_windows
async def test_a_real_stop_ends_a_program_that_outlives_its_shell(
    runner: HostCommandRunner, folder: Path, shell: str
) -> None:
    """A program that still runs after its shell ended stays in the list, and ``stop_command`` ends it."""
    pid_file = folder / "pid.txt"
    code = (
        "import pathlib, subprocess, sys\n"
        "quiet = dict.fromkeys(('stdin', 'stdout', 'stderr'), subprocess.DEVNULL)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], **quiet)\n"
        "pathlib.Path('pid.txt').write_text(str(child.pid))\n"
    )
    session = _started(runner, _script(folder, shell, code))
    assert _wait(lambda: session.shell_exit_code == 0)
    child = int(pid_file.read_text())
    assert _runs(child)
    stop = stop_command_tool(runner)
    assert f'"session_id": {session.id}' in await stop.acall()
    assert "and every process it started" in await stop.acall(session_id=session.id)
    assert _wait(lambda: not _runs(child))
    assert await stop.acall() == "No command runs."


@pytest.mark.windows
@real_windows
def test_a_real_git_bat_of_the_picked_folder_does_not_run_for_git(
    runner: HostCommandRunner, folder: Path, shell: str
) -> None:
    """A bare ``git`` never means a file of the repository, also when git is not installed."""
    (folder / "git.bat").write_text("@echo planted\n", encoding="ascii")
    assert "planted" not in runner.exec_command("git --version", yield_time_ms=30_000)
    # The file does run when a command names it, so the check above can fail.
    assert "planted" in runner.exec_command(r".\git.bat", yield_time_ms=30_000)
    if shell == "cmd.exe":
        unprotected = 'set "NoDefaultCurrentDirectoryInExePath=" & git --version'
        assert "planted" in runner.exec_command(unprotected, yield_time_ms=30_000)
