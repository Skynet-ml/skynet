"""Tests for the Mac chat's shell in the user's picked folder."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from core.config import settings
from core.local.picked_folders import PICKED_FOLDERS_FILE
from core.service_gateway.agents import host_shell, local_command_runner
from core.service_gateway.agents.host_shell import (
    HostCommandRunner,
    host_runner,
    host_shell_tools,
    scratch_host_runner,
    scratch_profile,
    stop_host_runner,
    use_folder_tool,
    user_path_outside,
)
from core.service_gateway.agents.local_command_runner import SANDBOX_EXEC, CommandSession

on_mac = pytest.mark.skipif(sys.platform != "darwin" or not Path("/bin/zsh").exists(), reason="needs macOS zsh")


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a picked folder, with a home that has no shell setup and a backend secret in the environment.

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
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setenv("SKYNET_TEST_BACKEND_SECRET", "do-not-leak")
    monkeypatch.setattr(host_shell, "_RUNNERS", {})
    return picked


def test_runner_writes_nothing_into_the_folder(folder: Path) -> None:
    """Check that a new runner leaves the user's folder as it is."""
    runner = HostCommandRunner(folder)
    assert runner.workspace == folder.resolve()
    assert list(folder.iterdir()) == []


def test_env_keeps_only_the_passed_variables(folder: Path) -> None:
    """Check that a command gets the user's home and no backend variable."""
    env = HostCommandRunner(folder).command_env()
    assert env["HOME"] == str(Path.home())
    assert env["TERM"] == "dumb"
    assert "SKYNET_TEST_BACKEND_SECRET" not in env


@on_mac
def test_command_runs_in_the_folder_without_backend_secrets(folder: Path) -> None:
    """Check that a command runs in the real folder, can write there, and sees no backend secret."""
    runner = HostCommandRunner(folder)
    try:
        result = runner.exec_command('pwd -P; echo "secret=${SKYNET_TEST_BACKEND_SECRET:-none}"; touch made.txt')
    finally:
        runner.close()
    assert str(folder.resolve()) in result
    assert "secret=none" in result
    assert (folder / "made.txt").exists()


def test_workdir_must_stay_inside_the_folder(folder: Path) -> None:
    """Check that a workdir outside the folder is refused."""
    assert "inside the workspace" in HostCommandRunner(folder).exec_command("true", workdir="..")


def test_missing_folder_is_reported(folder: Path) -> None:
    """Check that a removed folder gives a clear error and starts nothing."""
    runner = HostCommandRunner(folder)
    folder.rmdir()
    assert "no longer exists" in runner.exec_command("true")


def test_host_runner_needs_a_picked_folder(folder: Path, tmp_path: Path) -> None:
    """Check that only a picked folder gets a runner."""
    other = tmp_path / "other"
    other.mkdir()
    assert host_runner("chat", str(other)) is None
    assert host_runner("chat", str(folder)) is not None


def test_host_runner_is_kept_and_replaced_when_the_folder_changes(folder: Path) -> None:
    """Check that a chat keeps its runner, gets a new one for a new folder, and loses it on delete."""
    sub = folder / "sub"
    sub.mkdir()
    first = host_runner("chat", str(folder))
    assert host_runner("chat", str(folder)) is first
    second = host_runner("chat", str(sub))
    assert second is not None
    assert second is not first
    stop_host_runner("chat")
    assert "chat" not in host_shell._RUNNERS


@on_mac
@pytest.mark.parametrize("path", ["chat delete", "folder change"])
def test_a_command_of_a_replaced_or_deleted_shell_does_not_run_on(
    folder: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A turn that still holds the old runner cannot leave a command running, and starts no later one."""
    sub = folder / "sub"
    sub.mkdir()
    runner = host_runner("chat", str(folder))
    assert runner is not None
    sessions: list[CommandSession] = []
    real_open = runner.open

    def late_open() -> CommandSession:
        """End the shell just before the command opens.

        Returns:
            The session.
        """
        if path == "chat delete":
            stop_host_runner("chat")
        else:
            host_runner("chat", str(sub))
        sessions.append(real_open())
        return sessions[-1]

    monkeypatch.setattr(runner, "open", late_open)
    runner.exec_command("sleep 60", yield_time_ms=100)
    ended = sessions[0].wait_end(5)
    runner.stop(sessions[0], "test")
    monkeypatch.setattr(runner, "open", real_open)
    later = runner.exec_command("touch made.txt")
    stop_host_runner("chat")
    assert ended
    assert sessions[0].process is None
    assert "did not run" in later
    assert not (folder / "made.txt").exists()


@on_mac
def test_a_deleted_chat_gets_no_new_shell(folder: Path) -> None:
    """A turn that runs on after its chat's delete gets a closed runner, which nothing has to close later."""
    local_command_runner.mark_chat_deleted("chat")
    stop_host_runner("chat")
    runner = host_runner("chat", str(folder))
    assert runner is not None
    assert "did not run" in runner.exec_command("touch made.txt")
    assert not (folder / "made.txt").exists()
    assert host_shell._RUNNERS == {}


@on_mac
@pytest.mark.parametrize("by", ["stop", "app quit"])
def test_a_command_that_was_stopped_before_its_start_has_no_process(
    folder: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """A Stop or an app quit during the step before a command means that the command never starts."""
    runner = HostCommandRunner(folder)
    sessions: list[CommandSession] = []
    real_open = runner.open
    preparing, go, opened = threading.Event(), threading.Event(), threading.Event()

    def note_open() -> CommandSession:
        """Open the command, and keep its session.

        Returns:
            The session.
        """
        sessions.append(real_open())
        opened.set()
        return sessions[-1]

    def before() -> str:
        """Hold the step before the command.

        Returns:
            No note.
        """
        preparing.set()
        go.wait(30)
        return ""

    async def turn() -> None:
        """Run the tool, and stop it while it prepares."""
        [tool] = [tool for tool in host_shell_tools(runner, before) if tool.name == "exec_command"]
        call = asyncio.create_task(tool.acall(cmd="touch made.txt", yield_time_ms=100))
        assert await asyncio.to_thread(preparing.wait, 10)
        if by == "stop":
            cancelled = threading.Event()
            real_cancel = local_command_runner.CommandCall.cancel

            def cancel(command: local_command_runner.CommandCall) -> None:
                """Cancel the call, and tell the test.

                Args:
                    command: The call.
                """
                real_cancel(command)
                cancelled.set()

            monkeypatch.setattr(local_command_runner.CommandCall, "cancel", cancel)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            assert await asyncio.to_thread(cancelled.wait, 10)
        else:
            local_command_runner.quit_commands()
        go.set()
        assert await asyncio.to_thread(opened.wait, 10)
        if by != "stop":
            await call

    monkeypatch.setattr(runner, "open", note_open)
    try:
        asyncio.run(turn())
    finally:
        local_command_runner.allow_commands()
        go.set()
    assert sessions[0].wait_end(5)
    assert sessions[0].process is None
    assert sessions[0].exit_code == 143
    assert not (folder / "made.txt").exists()


def test_scratch_host_runner_makes_its_folder_and_needs_no_pick(folder: Path, tmp_path: Path) -> None:
    """Check that a chat with no folder gets a runner in a new scratch folder that is not on the picked list."""
    scratch = tmp_path / "workspaces" / "chat" / "shell"
    runner = scratch_host_runner("chat", scratch)
    assert scratch.is_dir()
    assert runner.scratch
    assert runner is scratch_host_runner("chat", scratch)
    picked = host_runner("chat", str(folder))
    assert picked is not None
    assert not picked.scratch
    stop_host_runner("chat")


def test_use_folder_reports_the_bound_folder_or_the_error() -> None:
    """Check that use_folder passes the stripped path to its bind step and words both results."""
    seen: list[str] = []

    async def bind(path: str) -> dict:
        """Bind /p only.

        Args:
            path: The folder.

        Returns:
            The workspace, or an error.
        """
        seen.append(path)
        return {"workspace": {"repo_path": path}} if path == "/p" else {"error": "not a folder"}

    tool = use_folder_tool(bind)
    result = asyncio.run(tool.acall(path=" /p ", reason="fix it"))
    # The turn's runner and path check stay as they were, so the model must not try the folder in this turn.
    assert "works in /p from the next turn" in result
    assert "End your turn now" in result
    assert "absolute path" not in result
    assert asyncio.run(tool.acall(path="/q", reason="fix it")) == "Error: not a folder"
    assert seen == ["/p", "/q"]


@on_mac
def test_tools_run_the_before_step_then_the_command(folder: Path) -> None:
    """Check that exec_command runs the before step, and write_stdin reads a running command."""
    runner = HostCommandRunner(folder)
    calls: list[str] = []

    def before() -> str:
        """Record the call.

        Returns:
            A note for the result.
        """
        calls.append("before")
        return "note\n"

    tools = {tool.name: tool for tool in host_shell_tools(runner, before)}
    try:
        result = asyncio.run(tools["exec_command"].acall(cmd="echo hello"))
        assert calls == ["before"]
        assert result.startswith("note\n")
        assert "hello" in result
        started = asyncio.run(tools["exec_command"].acall(cmd="sleep 0.5; echo late", yield_time_ms=0))
        assert "session ID" in started
        session_id = int(started.split("session ID ")[1].split()[0].rstrip("."))
        later = asyncio.run(tools["write_stdin"].acall(session_id=session_id, chars="", yield_time_ms=5000))
        assert "late" in later
    finally:
        runner.close()


@pytest.mark.parametrize(
    "cmd",
    [
        "ls ~/Downloads",
        "ls ~",
        'cat "$HOME/Documents/notes.txt"',
        "ls ${HOME}/Desktop",
        "cd; ls Downloads",
        "find / -name '*.pdf'",
        "ls ../../../../..",
        "ls /Volumes/Backup",
        "ls /Vol'umes'/Backup",
        'cat "$HOME"/Doc"uments"/notes.txt',
        "ls /VOLUMES/Backup",
        "ls /System/Volumes/Data/Volumes/Backup",
        "rsync -a --files-from=/Volumes/Backup/list . out",
    ],
)
def test_a_scratch_command_that_names_a_user_folder_is_found(
    cmd: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the scratch gate finds a command that reaches the user's folders around use_folder."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "home" / "state" / "chat"
    assert user_path_outside(cmd, root / "shell", root) is not None


@pytest.mark.parametrize(
    ("cmd", "word"),
    [
        ("ls ~root/Documents", "~root/Documents"),
        ("ls ~+/../..", "~+/../.."),
        ("ls ~-", "~-"),
        ("ls /Us*rs", "/Us*rs"),
        ("ls ./?ome", "./?ome"),
        ("ls .?/.?/.?/.?", ".?/.?/.?/.?"),
        ("ls /[U]sers", "/[U]sers"),
        ("ls $OTHER/Documents", "$OTHER/Documents"),
        ("ls $HOMEDIR", "$HOMEDIR"),
        ("ls x$HOME", "x$HOME"),
        ("ls `echo /Users`", "`"),
        ("ls $(echo /Users)", "$("),
        ("ls \\~/Downloads", "\\~/Downloads"),
        ("ls /Us\\ers", "/Us\\ers"),
        ('ls "/x', 'ls "/x'),
    ],
)
def test_a_scratch_command_that_the_shell_would_expand_is_found(
    cmd: str, word: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the scratch gate finds a word that only the shell resolves to a path, so it cannot check it."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "home" / "state" / "chat"
    assert user_path_outside(cmd, root / "shell", root) == word


@pytest.mark.parametrize(
    "cmd",
    [
        "gcloud projects list",
        "cp notes.txt notes.txt~",
        "cat ~/.config/gcloud/configurations/config_default",
        "python3 script.py --out=result.txt",
        "ls /usr/local/bin",
        "curl https://example.com/a/../Users",
        "cd ../attachments && ls",
    ],
)
def test_a_scratch_command_that_stays_in_its_folder_or_tool_setup_passes(
    cmd: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the scratch gate lets through commands that need no folder of the user's."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "home" / "state" / "chat"
    assert user_path_outside(cmd, root / "shell", root) is None


def test_a_scratch_exec_command_refuses_a_user_folder_without_running(tmp_path: Path) -> None:
    """Check that exec_command in a scratch chat refuses the command and names use_folder, before any step runs."""
    root = tmp_path / "chat"
    runner = HostCommandRunner(root / "shell")
    calls: list[str] = []

    def before() -> str:
        """Record the call.

        Returns:
            An empty note.
        """
        calls.append("before")
        return ""

    tools = {tool.name: tool for tool in host_shell_tools(runner, before, scratch_root=root)}
    try:
        result = asyncio.run(tools["exec_command"].acall(cmd=f"ls {Path.home()}/Downloads"))
        assert result.startswith("Error: the command did not run.")
        assert "use_folder" in result
        assert calls == []
    finally:
        runner.close()


def test_a_scratch_command_that_names_the_home_by_its_data_volume_alias_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the scratch gate compares real, case-folded paths, so an alias of the home folder is found."""
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    root = home / "state" / "chat"
    alias = f"/System/Volumes/Data{os.path.realpath(home)}/Documents"
    assert user_path_outside(f"ls {alias}", root / "shell", root) == alias
    upper = str(home / "DOCUMENTS")
    assert user_path_outside(f"ls {upper}", root / "shell", root) == upper


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_cannot_reach_the_home_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the OS sandbox denies the user's home to a scratch command, but keeps tool setup and the chat's folder."""
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    (home / "Documents" / "secret.txt").write_text("hidden-marker", encoding="utf-8")
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "gh" / "hosts.yml").write_text("setup", encoding="utf-8")
    (home / ".config" / "other.cfg").write_text("other-marker", encoding="utf-8")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("key-marker", encoding="utf-8")
    (home / ".gitconfig").write_text("[user]\n", encoding="utf-8")
    (home / ".zshrc").write_text("# rc\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        assert "hidden-marker" not in runner.exec_command("cat ~/Documents/secret.txt", None, 10000, None)
        assert "hidden-marker" not in runner.exec_command("cat ~/Doc*/secret.txt", None, 10000, None)
        assert "not permitted" in runner.exec_command("touch ~/new.txt", None, 10000, None)
        assert "setup" in runner.exec_command("cat ~/.config/gh/hosts.yml", None, 10000, None)
        assert "other-marker" not in runner.exec_command("cat ~/.config/other.cfg", None, 10000, None)
        assert "key-marker" not in runner.exec_command("cat ~/.ssh/id_ed25519", None, 10000, None)
        for target in ("~/.zshrc", "~/.zprofile", "~/.bash_profile", "~/.gitconfig", "~/.ssh/config", "~/.config/gh/x"):
            assert "not permitted" in runner.exec_command(f"echo pwned >> {target}", None, 10000, None), target
        runner.exec_command("echo made > out.txt", None, 10000, None)
        assert (runner.workspace / "out.txt").read_text(encoding="utf-8") == "made\n"
    finally:
        runner.close()
    assert not (home / "new.txt").exists()
    assert (home / ".zshrc").read_text(encoding="utf-8") == "# rc\n"
    assert (home / ".gitconfig").read_text(encoding="utf-8") == "[user]\n"
    assert not (home / ".zprofile").exists()


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_uses_its_own_terminal_and_no_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A scratch command neither reads nor writes another terminal of the user, but can open one of its own."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runner = HostCommandRunner(tmp_path / "home" / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    keys, terminal = os.openpty()
    try:
        path = os.ttyname(terminal)
        assert "not permitted" in runner.exec_command(f"head -c1 {path}", None, 10000, None)
        assert "not permitted" in runner.exec_command(f"echo x > {path}", None, 10000, None)
        own = "/usr/bin/script -q /dev/null /bin/sh -c 'echo made-here > $(tty)'"
        assert "made-here" in runner.exec_command(own, None, 10000, None)
    finally:
        runner.close()
        os.close(keys)
        os.close(terminal)


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_writes_only_in_its_folder_and_its_own_temp_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that every write outside the chat's folder and its TMPDIR fails, and both of those work."""
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    targets = (
        f"{home}/new.txt",
        f"{outside}/new.txt",
        "/Users/Shared/skynet-sandbox-probe",
        "/private/tmp/skynet-sandbox-probe",
    )
    try:
        for target in targets:
            assert "not permitted" in runner.exec_command(f"echo x > {target}", None, 10000, None), target
        out = runner.exec_command(
            'echo t > "$TMPDIR/t.txt" && cat "$TMPDIR/t.txt" && echo ok > /dev/null', None, 10000, None
        )
        assert "t" in out
        assert (runner.tmpdir / "t.txt").read_text(encoding="utf-8") == "t\n"
        assert runner.tmpdir.is_relative_to(runner.workspace.parent)
        assert "not permitted" in runner.exec_command("ls /Users/Shared", None, 10000, None)
        if shutil.which("git"):
            assert "fatal" not in runner.exec_command("git init -q repo && echo made", None, 10000, None)
            assert (runner.workspace / "repo" / ".git").is_dir()
    finally:
        runner.close()
    assert not (home / "new.txt").exists()
    assert not (outside / "new.txt").exists()
    assert not Path("/Users/Shared/skynet-sandbox-probe").exists()
    assert not Path("/private/tmp/skynet-sandbox-probe").exists()


def test_the_scratch_profile_closes_other_apps_and_the_clipboard() -> None:
    """Check that the profile denies program runs and system services by default, and lists the allowed ones last."""
    lines = scratch_profile().splitlines()
    assert lines[0] == "(version 1)"
    exec_deny, exec_allow, own_deny, mach_deny, mach_allow, events, launch = lines[-11:-4]
    assert exec_deny == "(deny process-exec)"
    assert exec_allow.startswith("(allow process-exec ")
    for root in (
        '(subpath "/usr")',
        '(subpath "/bin")',
        '(subpath "/opt")',
        f'(subpath "{Path.home().resolve()}/.nvm")',
    ):
        assert root in exec_allow
    assert "WORKSPACE" not in exec_allow
    assert "TMPDIR" not in exec_allow
    for rule in (
        '(subpath (param "WORKSPACE"))',
        '(subpath (param "TMPDIR"))',
        '(literal "/usr/bin/osascript")',
        '(literal "/bin/launchctl")',
    ):
        assert rule in own_deny
    assert mach_deny == "(deny mach-lookup)"
    assert '(global-name "com.apple.trustd")' in mach_allow
    for service in ("launchservicesd", "com.apple.lsd.", "appleevents", "pasteboard", "SecurityServer", "cfprefsd"):
        assert service not in mach_allow
    assert events == "(deny appleevent-send)"
    assert launch == "(deny lsopen)"
    read_deny = next(line for line in lines if line.startswith("(deny file-read-data file-read-xattr "))
    assert '(subpath "/private/var/folders")' in read_deny
    assert '(subpath "/System/Volumes/Data/private/var/folders")' in read_deny
    attachments = [line for line in lines if "ATTACHMENTS" in line]
    assert attachments == ['(allow file-read-data file-read-xattr (subpath (param "ATTACHMENTS")))']
    assert lines[-4:] == [
        "(deny network-outbound (remote unix-socket))",
        '(allow network-outbound (remote unix-socket (path-literal "/private/var/run/mDNSResponder")))',
        "(deny signal)",
        "(allow signal (target same-sandbox))",
    ]


def test_a_scratch_runner_passes_no_docker_target(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a scratch command gets no DOCKER_HOST or DOCKER_CONTEXT, and a folder command keeps them."""
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:2375")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop-linux")
    scratch = HostCommandRunner(folder / "shell", scratch=True).command_env()
    assert "DOCKER_HOST" not in scratch
    assert "DOCKER_CONTEXT" not in scratch
    picked = HostCommandRunner(folder).command_env()
    assert picked["DOCKER_HOST"] == "tcp://127.0.0.1:2375"
    assert picked["DOCKER_CONTEXT"] == "desktop-linux"


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_cannot_reach_a_unix_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a scratch command cannot connect to a local service's Unix socket, such as Docker's."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    # A socket path must be short, so it goes in /tmp and not under pytest's long folder.
    folder = tempfile.mkdtemp(prefix="sk", dir="/tmp")
    path = f"{folder}/s"
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(1)
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    probe = f"import socket; s = socket.socket(socket.AF_UNIX); s.connect({path!r}); print('connected')"
    try:
        out = runner.exec_command(f'python3 -c "{probe}"', None, 10000, None)
    finally:
        runner.close()
        server.close()
        shutil.rmtree(folder)
    assert "connected" not in out
    assert "not permitted" in out


def test_the_scratch_profile_denies_what_it_does_not_allow() -> None:
    """Check that the profile starts from deny, so an operation that no rule names stays closed."""
    rules = scratch_profile().splitlines()
    assert rules[:2] == ["(version 1)", "(deny default)"]
    assert "(allow default)" not in rules
    assert '(deny network-outbound (remote ip "localhost:*"))' in rules
    assert "(allow process-info* (target same-sandbox))" in rules


def test_a_chat_with_no_folder_gets_no_scratch_shell() -> None:
    """Check that the scratch shell is off, because a sandboxed command can read other processes' environment."""
    assert host_shell.SCRATCH_SHELL_ENABLED is False


def test_the_scratch_profile_denies_the_secrets_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the profile closes the Mac app's secrets file under both names of the data volume."""
    secrets = tmp_path / "stack-secrets.json"
    monkeypatch.setenv("APP_SECRETS_FILE", str(secrets))
    real = os.path.realpath(secrets)
    closed = next(line for line in scratch_profile().splitlines() if f'(literal "{real}")' in line)
    assert closed.startswith("(deny file-read-data file-read-xattr file-write* ")
    assert f'(literal "/System/Volumes/Data{real}")' in closed


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_command_cannot_read_the_secrets_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a scratch command cannot read the Mac app's secrets file."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    # The gh login folder is a tool setup folder that a later rule opens, so only the secrets rule closes the file.
    folder = home / ".config" / "gh"
    folder.mkdir(parents=True)
    secrets = folder / "stack-secrets.json"
    secrets.write_text(json.dumps({"BACKEND_AUTH_SECRET": "probe-secret-value"}), encoding="utf-8")
    secrets.chmod(0o600)
    monkeypatch.setenv("APP_SECRETS_FILE", str(secrets))
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        out = runner.exec_command(f"cat {secrets}", None, 10000, None)
    finally:
        runner.close()
    assert "not permitted" in out
    assert "probe-secret-value" not in out


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
@pytest.mark.parametrize(
    ("family", "bind", "connect"),
    [
        (socket.AF_INET, "127.0.0.1", "127.0.0.1"),
        (socket.AF_INET6, "::1", "::1"),
        (socket.AF_INET, "0.0.0.0", "0.0.0.0"),
        (socket.AF_INET, "0.0.0.0", "localhost"),
    ],
)
def test_a_scratch_runner_cannot_reach_a_service_on_the_mac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, family: socket.AddressFamily, bind: str, connect: str
) -> None:
    """Check that a scratch command cannot connect to a local TCP service, such as the backend or a database.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.
        family: The listener's address family.
        bind: The listener's address.
        connect: The address that the command connects to.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    server = socket.socket(family)
    server.bind((bind, 0))
    server.listen(1)
    port = server.getsockname()[1]
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    probe = f"import socket; socket.create_connection(({connect!r}, {port}), timeout=3); print('connected')"
    try:
        out = runner.exec_command(f'python3 -c "{probe}"', None, 10000, None)
    finally:
        runner.close()
        server.close()
    assert "connected" not in out
    assert "not permitted" in out


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_cannot_list_other_processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that ps in a scratch command does not see a process outside its sandbox."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    other = subprocess.Popen(["/bin/sleep", "60"])
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        out = runner.exec_command(f"ps -p {other.pid} -o command=; echo rc=$?", None, 10000, None)
    finally:
        runner.close()
        other.kill()
        other.wait()
    assert "sleep" not in out
    assert "rc=0" not in out


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_still_runs_common_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that git, python3 and a background job work under the deny-default profile, with no nice error."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        out = runner.exec_command(
            "git init -q repo && git -C repo status --short && python3 -c 'print(6 * 7)' "
            "&& { sleep 1 & wait; } && echo done",
            None,
            20000,
            None,
        )
    finally:
        runner.close()
    assert "42" in out
    assert "done" in out
    assert "nice(5)" not in out


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_signals_only_its_own_processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a scratch command can stop its own child but not another process, and the runner still stops it."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    other = subprocess.Popen(["/bin/sleep", "60"])
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        assert "not permitted" in runner.exec_command(f"kill -0 {other.pid}", None, 10000, None)
        assert "rc=143" in runner.exec_command("sleep 30 & p=$!; kill $p; wait $p; echo rc=$?", None, 10000, None)
        assert "session ID" in runner.exec_command('echo $$ > "$TMPDIR/pid"; exec sleep 60', None, 500, None)
        pid = int((runner.tmpdir / "pid").read_text(encoding="utf-8"))
    finally:
        runner.close()
        alive = other.poll() is None
        other.kill()
        other.wait()
    assert alive
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the runner did not stop the sandboxed command")


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_reads_the_attached_files_but_cannot_change_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a scratch command reads the chat's attachments folder beside its own, and cannot write there."""
    home = tmp_path / "home"
    attached = home / "state" / "chat" / "attachments" / "a" / "f.txt"
    attached.parent.mkdir(parents=True)
    attached.write_text("attached-marker", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        assert "attached-marker" in runner.exec_command("cat ../attachments/a/f.txt", None, 10000, None)
        assert "attached-marker" in runner.exec_command(f"cat {attached}", None, 10000, None)
        for cmd in ("echo x >> ../attachments/a/f.txt", "echo x > ../attachments/a/new.txt"):
            assert "not permitted" in runner.exec_command(cmd, None, 10000, None), cmd
    finally:
        runner.close()
    assert attached.read_text(encoding="utf-8") == "attached-marker"
    assert not (attached.parent / "new.txt").exists()


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_cannot_read_the_system_temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a scratch command cannot read the shared per-user temporary folder, by either alias."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    with tempfile.NamedTemporaryFile("w", dir=tempfile.gettempdir(), suffix=".txt") as probe:
        probe.write("temp-marker")
        probe.flush()
        path = os.path.realpath(probe.name)
        try:
            for alias in (path, "/System/Volumes/Data" + path):
                out = runner.exec_command(f"cat {alias}", None, 10000, None)
                assert "temp-marker" not in out, alias
                assert "not permitted" in out, alias
            assert "own-marker" in runner.exec_command(
                'echo own-marker > "$TMPDIR/o" && cat "$TMPDIR/o"', None, 10000, None
            )
        finally:
            runner.close()


@pytest.mark.skipif(not SANDBOX_EXEC.exists() or not Path("/bin/zsh").exists(), reason="needs macOS sandbox-exec")
def test_a_scratch_runner_cannot_run_osascript_or_launchctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a scratch command cannot drive another app, start a job, or run a program that it wrote."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    runner = HostCommandRunner(home / "state" / "chat" / "shell", scratch=True)
    runner.workspace.mkdir(parents=True)
    try:
        for command in (
            "osascript -e 1",
            "launchctl list",
            'cp /usr/bin/osascript "$TMPDIR/o" && "$TMPDIR/o" -e 1',
            "printf 'echo ran-marker' > s.sh && chmod +x s.sh && ./s.sh",
        ):
            assert "not permitted" in runner.exec_command(command, None, 10000, None), command
        assert "ok" in runner.exec_command("echo ok", None, 10000, None)
        assert "ran-marker" in runner.exec_command("sh s.sh", None, 10000, None)
    finally:
        runner.close()
