"""Tests for the OS sandbox around the commands of a Mac chat.

The tests that start the real runtime need its launcher in ``SKYNET_TEST_SANDBOX_RUNTIME``: a script
that runs the ``dist/cli.js`` of the version that ``desktop/sandbox-runtime`` pins. They start no vendor CLI.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import dspy
import pytest

from core.config import settings
from core.service_gateway.agents import os_sandbox
from core.service_gateway.agents.host_shell import HostCommandRunner, host_shell_tools, runs_in_sandbox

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
    monkeypatch.setenv("APP_SECRETS_FILE", str(root / "data" / "secrets.json"))
    monkeypatch.setenv(os_sandbox.SANDBOX_RUNTIME_ENV, RUNTIME)
    yield made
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
    assert files["denyWrite"] == files["denyRead"]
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


@real
def test_a_bad_host_runs_nothing(chat: Chat) -> None:
    """Check that the runtime refuses a pattern that opens every host, and does not start the command."""
    chat.run("touch made", allowed_domains=["*"])
    assert not (chat.folder / "made").exists()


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
            cmd="sleep 300 & echo $! > bg; /bin/sh -c 'echo $$ > child; sleep 301; true'", yield_time_ms=3000
        )
    )
    pids = [int((chat.folder / name).read_text()) for name in ("bg", "child")]
    assert all(_alive(pid) for pid in pids)
    chat.runner.stop_all("test")
    deadline = time.monotonic() + 10
    while any(_alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not any(_alive(pid) for pid in pids)
