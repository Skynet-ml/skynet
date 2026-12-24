"""Tests for the CLI login folders and their helper VMs, with a fake Apple container environment."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ...config import Settings
from ...sandbox.environment import ExecResult
from ...sandbox.errors import SandboxInfraError
from ...sandbox.resources import HostMount
from .. import cli_login, cli_login_folders, cli_quota

TOKEN = "secret-token-value-that-must-never-leave"
# Every held fake sign-in, released after each test so no worker thread outlives it.
_releases: list[threading.Event] = []


class FakeEnvironment:
    """Stand in for ``AppleContainerEnvironment``: record the spec and commands, run scripted effects."""

    instances: list[FakeEnvironment] = []
    script: Callable[[FakeEnvironment, str, dict[str, Any]], Any] | None = None
    fail_start = False

    def __init__(self, spec: Any, *, image: str | None = None, container_bin: str | None = None) -> None:
        """Keep the spec and options.

        Args:
            spec: The sandbox spec.
            image: The image to boot.
            container_bin: The container CLI.
        """
        self.spec = spec
        self.image = image
        self.container_bin = container_bin
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.started = False
        self.stopped = False
        FakeEnvironment.instances.append(self)

    @property
    def home(self) -> Path:
        """Return the host folder mounted at the guest home."""
        return Path(self.spec.mounts[0].host_path)

    async def start(self) -> None:
        """Start, or fail like a VM that cannot boot."""
        if FakeEnvironment.fail_start:
            raise SandboxInfraError("no VM")
        self.started = True

    async def stop(self) -> None:
        """Stop the VM."""
        self.stopped = True

    async def exec(self, command: str, **options: Any) -> ExecResult:
        """Record the command and run the test's script for it.

        Args:
            command: The shell command.
            **options: ``cwd``, ``env``, ``timeout_sec``, ``on_output`` and ``sudo``.

        Returns:
            The script's result, or exit 0.
        """
        self.commands.append((command, options))
        result = await _maybe_await(FakeEnvironment.script(self, command, options)) if FakeEnvironment.script else None
        return result if isinstance(result, ExecResult) else ExecResult(exit_code=0 if result is None else int(result))


async def _maybe_await(value: Any) -> Any:
    """Await ``value`` when it is a coroutine.

    Args:
        value: Any value.

    Returns:
        The value, or what it awaits to.
    """
    return await value if asyncio.iscoroutine(value) else value


@pytest.fixture(autouse=True)
def _fake_vms(monkeypatch: pytest.MonkeyPatch):
    """Use the fake environment and start every test with no locks, sign-ins or refresher."""
    FakeEnvironment.instances = []
    FakeEnvironment.script = None
    FakeEnvironment.fail_start = False
    monkeypatch.setattr(cli_login_folders, "environment_factory", FakeEnvironment)
    monkeypatch.setattr(cli_login_folders, "_refresher", None)
    cli_login_folders._locks.clear()
    cli_login_folders._logins.clear()
    cli_login_folders._refresh_failed_at.clear()
    yield
    for release in _releases:
        release.set()
    _releases.clear()
    for state in list(cli_login_folders._logins.values()):
        state["task"].get_loop().call_soon_threadsafe(state["task"].cancel)
    cli_login_folders._logins.clear()
    cli_login_folders._locks.clear()


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Return Mac app settings with Apple container VMs and a state folder under ``tmp_path``.

    Args:
        tmp_path: The test folder.
        **overrides: Settings to change.

    Returns:
        The settings.
    """
    values: dict[str, Any] = {
        "local_state_dir": str(tmp_path / "state"),
        "local_sandbox_provider": "apple_container",
        "local_sandbox_image": "skynet-local-sandbox:test",
        "container_bin": "/fake/container",
    }
    values.update(overrides)
    return Settings(**values)


def _install(settings: Settings, cli: Any = "claude") -> Path:
    """Put a fake CLI binary into the vendor's master folder.

    Args:
        settings: The test settings.
        cli: The vendor CLI.

    Returns:
        The master folder.
    """
    home = cli_login_folders.master_dir(cli, settings)
    binary = home / ".local" / "bin" / cli_login_folders.VENDORS[cli].binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    _program(home / ".local" / "share" / cli / "versions" / "1.0.0")
    # Like the real installers: an absolute link that resolves only inside the VM.
    binary.unlink(missing_ok=True)
    binary.symlink_to(f"/home/user/.local/share/{cli}/versions/1.0.0")
    return home


def _program(path: Path) -> Path:
    """Write a small executable file, like an installed CLI.

    Args:
        path: Where to write it; missing folders are made.

    Returns:
        The path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_claude_token(home: Path) -> Path:
    """Write the file that ``claude setup-token`` leaves in the master, with a fake token.

    Args:
        home: The login folder.

    Returns:
        The file path.
    """
    path = home / cli_login_folders.CLAUDE_TOKEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TOKEN + "\n", encoding="utf-8")
    path.chmod(0o644)
    return path


def _jwt(exp: float) -> str:
    """Return a fake JWT whose payload has ``exp`` and a secret field.

    Args:
        exp: The ``exp`` claim.

    Returns:
        The token text.
    """
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp, "secret": TOKEN}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{payload}.{TOKEN}"


def _write_codex_login(home: Path, last_refresh: float | None, access_expires: float | None = None) -> Path:
    """Write a Codex ``auth.json`` with fake tokens.

    Args:
        home: The login folder.
        last_refresh: ``last_refresh`` as Unix seconds, or ``None`` to leave it out.
        access_expires: The access token's ``exp``, or ``None`` for no access token.

    Returns:
        The file path.
    """
    path = home / ".codex" / "auth.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tokens: dict[str, Any] = {"refresh_token": TOKEN}
    if access_expires is not None:
        tokens["access_token"] = _jwt(access_expires)
    data: dict[str, Any] = {"tokens": tokens}
    if last_refresh is not None:
        data["last_refresh"] = datetime.fromtimestamp(last_refresh, UTC).isoformat().replace("+00:00", "Z")
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)
    return path


DAY = 86400.0


def _mode(path: Path) -> int:
    """Return the permission bits of ``path``.

    Args:
        path: A file or folder.

    Returns:
        The mode bits.
    """
    return stat.S_IMODE(path.stat().st_mode)


def test_master_folder_is_private_and_leaves_the_state_folder_alone(tmp_path: Path) -> None:
    """The master folder and its parent are 0700; the app's own state folder keeps its mode."""
    settings = _settings(tmp_path)
    state = Path(settings.local_state_dir)
    state.mkdir(mode=0o755)
    state.chmod(0o755)
    home = cli_login_folders.master_dir("codex", settings)
    assert home == state / "cli-logins" / "codex"
    assert _mode(home) == 0o700
    assert _mode(home.parent) == 0o700
    assert _mode(state) == 0o755


def test_state_is_not_installed_without_a_vm(tmp_path: Path) -> None:
    """A folder with no CLI binary reports not_installed and starts no VM."""
    assert cli_login_folders.login_state("codex", _settings(tmp_path)) == {"status": "not_installed"}
    assert FakeEnvironment.instances == []


@pytest.mark.parametrize(("exit_code", "status"), [(0, "signed_in"), (1, "signed_out")])
def test_state_runs_the_status_command_offline_on_the_master(tmp_path: Path, exit_code: int, status: str) -> None:
    """The status check runs in a helper VM with no network that mounts the master at /home/user."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    FakeEnvironment.script = lambda _env, _command, _options: exit_code
    assert cli_login_folders.login_state("codex", settings) == {"status": status}
    (vm,) = FakeEnvironment.instances
    assert vm.spec.mounts == (HostMount(str(home), "/home/user"),)
    assert vm.spec.network_disabled is True
    assert vm.spec.allowed_hosts == ()
    assert vm.image == "skynet-local-sandbox:test"
    assert vm.container_bin == "/fake/container"
    assert vm.started
    assert vm.stopped
    command, options = vm.commands[0]
    assert command.startswith("codex login status")
    assert command.endswith(">/dev/null 2>&1")
    assert options["sudo"] is True
    assert options["cwd"] == "/home/user"


@pytest.mark.parametrize("name", ["antigravity-oauth-token", "antigravity-oauth-token-unified"])
def test_antigravity_state_checks_the_token_file_without_a_vm(tmp_path: Path, name: str) -> None:
    """agy's status command verifies the token online, so the host checks the token file instead."""
    settings = _settings(tmp_path)
    home = _install(settings, "antigravity")
    assert cli_login_folders.login_state("antigravity", settings) == {"status": "signed_out"}
    token = home / ".gemini" / "antigravity-cli" / name
    token.parent.mkdir(parents=True)
    # agy keeps an empty session file next to its token; it is not a login.
    (token.parent / "antigravity-oauth-token-unified-session").touch()
    assert cli_login_folders.login_state("antigravity", settings) == {"status": "signed_out"}
    token.write_text("{}")
    assert cli_login_folders.login_state("antigravity", settings) == {"status": "signed_in"}
    assert FakeEnvironment.instances == []


def test_claude_state_checks_the_token_file_without_a_vm(tmp_path: Path) -> None:
    """Claude Code is signed in when its token file is there; the answer has its end date and no token."""
    settings = _settings(tmp_path)
    home = _install(settings)
    assert cli_login_folders.login_state("claude", settings) == {"status": "signed_out"}
    path = _write_claude_token(home)
    answer = cli_login_folders.login_state("claude", settings)
    assert answer["status"] == "signed_in"
    ends = datetime.fromisoformat(answer["expires_at"]).timestamp()
    assert ends == pytest.approx(path.stat().st_mtime + 365 * DAY)
    assert TOKEN not in json.dumps(answer)
    assert _mode(path) == 0o600
    assert FakeEnvironment.instances == []


def test_every_route_refuses_without_the_apple_container_image(tmp_path: Path) -> None:
    """Docker mode or a missing image gives error and starts no VM."""
    for settings in (
        _settings(tmp_path, local_sandbox_provider="docker", local_sandbox_image=""),
        _settings(tmp_path, local_sandbox_image=""),
    ):
        _install(settings, "codex")
        _install(settings)
        assert cli_login_folders.login_state("codex", settings) == {"status": "error"}
        assert cli_login_folders.install_cli("codex", settings) == {"status": "error"}
        assert cli_login_folders.start_login("claude", settings, url_wait=1)["status"] == "error"
        assert cli_login_folders.sign_out("codex", settings) == {"status": "error"}
        assert cli_login_folders.submit_login_code("claude", "x") == {"status": "error"}
    assert FakeEnvironment.instances == []


def test_a_state_folder_the_mount_cannot_carry_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A spec the provider refuses, such as a path with a comma, gives error and no exception."""
    settings = _settings(tmp_path, local_state_dir=str(tmp_path / "a,b"))
    _install(settings, "codex")
    monkeypatch.setattr(cli_login_folders, "environment_factory", cli_login_folders.AppleContainerEnvironment)
    assert cli_login_folders.login_state("codex", settings) == {"status": "error"}


def test_sign_in_goes_to_the_login_folder_only_when_the_cli_is_installed_there(tmp_path: Path) -> None:
    """Sign-in goes to the login folder only on Apple container VMs, after the setup step installs the CLI there."""
    settings = _settings(tmp_path)
    assert cli_login_folders.uses_login_folder("claude", settings) is False
    _install(settings)
    assert cli_login_folders.uses_login_folder("claude", settings) is True
    assert cli_login_folders.uses_login_folder("codex", settings) is False
    docker = _settings(tmp_path, local_sandbox_provider="docker", local_sandbox_image="")
    assert cli_login_folders.uses_login_folder("claude", docker) is False


def test_claude_login_token_reads_the_login_folder_token_only(tmp_path: Path) -> None:
    """The chat token comes from the login folder; no folder or no token gives None (SKY-1289)."""
    settings = _settings(tmp_path)
    assert cli_login_folders.claude_login_token(settings) is None
    home = _install(settings)
    assert cli_login_folders.claude_login_token(settings) is None
    token_file = home / cli_login_folders.CLAUDE_TOKEN_FILE
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text("  \n")
    assert cli_login_folders.claude_login_token(settings) is None
    token_file.write_text(f"{TOKEN}\n")
    assert cli_login_folders.claude_login_token(settings) == TOKEN


def test_install_reaches_only_the_installer_hosts(tmp_path: Path) -> None:
    """The installer runs with an allowlist of the vendor's installer hosts and must leave the binary."""
    settings = _settings(tmp_path)

    def install(env: FakeEnvironment, _command: str, _options: dict[str, Any]) -> int:
        """Act like the installer: write the binary into the mounted home."""
        _program(env.home / ".local" / "bin" / "agy")
        return 0

    FakeEnvironment.script = install
    assert cli_login_folders.install_cli("antigravity", settings) == {"status": "installed"}
    (vm,) = FakeEnvironment.instances
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["antigravity"].install_hosts
    assert vm.spec.network_disabled is False
    assert "https://antigravity.google/cli/install.sh" in vm.commands[0][0]
    assert vm.stopped


def test_install_without_the_binary_is_an_error(tmp_path: Path) -> None:
    """An installer that exits 0 but leaves no binary reports error."""
    assert cli_login_folders.install_cli("codex", _settings(tmp_path)) == {"status": "error"}


def test_install_reports_a_vm_that_does_not_start(tmp_path: Path) -> None:
    """A VM that cannot boot gives error, and the provider still gets its stop call."""
    FakeEnvironment.fail_start = True
    assert cli_login_folders.install_cli("codex", _settings(tmp_path)) == {"status": "error"}
    assert FakeEnvironment.instances[0].stopped


def _hold_login(output: str, release: threading.Event) -> Callable[..., Any]:
    """Return a script that prints ``output`` for the login command, then waits for ``release``.

    Args:
        output: What the CLI prints.
        release: Set by the test to let the sign-in end.

    Returns:
        The fake script.
    """

    _releases.append(release)

    async def script(_env: FakeEnvironment, command: str, options: dict[str, Any]) -> int:
        """Print and wait for the login command; answer other commands at once."""
        if "script -qfec" not in command:
            return 0
        options["on_output"]("stdout", output)
        await asyncio.to_thread(release.wait)
        return 0

    return script


def test_sign_in_returns_the_url_and_reuses_the_running_sign_in(tmp_path: Path) -> None:
    """The sign-in finds the URL in terminal output, and a second call starts no second VM."""
    settings = _settings(tmp_path)
    _install(settings)
    release = threading.Event()
    noise = (
        "\x1b[2J\x1b]8;;https://ignored.example\x07link\x1b]8;;\x07 Visit \x1b[1mhttps://claude.ai/oauth?x=1\x1b[0m\r\n"
    )
    FakeEnvironment.script = _hold_login(noise, release)
    first = cli_login.start_cli_login("claude", settings)
    assert first["status"] == "started"
    assert first["url"] == "https://claude.ai/oauth?x=1"
    assert first["user_code"] is None
    assert 0 < first["seconds_left"] <= cli_login_folders.LOGIN_SECONDS
    second = cli_login.start_cli_login("claude", settings)
    assert second["url"] == first["url"]
    assert cli_login_folders.login_state("claude", settings) == {"status": "signing_in"}
    (vm,) = FakeEnvironment.instances
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["claude"].login_hosts
    _command, options = vm.commands[0]
    assert options["sudo"] is True
    assert options["timeout_sec"] == cli_login_folders.LOGIN_SECONDS


def _wait_login(cli: Any) -> None:
    """Wait until the CLI's sign-in task ends.

    Args:
        cli: The vendor CLI.
    """
    task = cli_login_folders._logins[cli]["task"]
    deadline = time.monotonic() + 5
    while not task.done():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("cli", ["claude", "codex", "antigravity"])
def test_a_sign_in_that_works_tells_the_first_caller_once(tmp_path: Path, cli: Any) -> None:
    """The callback runs once, after the CLI's command ends, also when a second call reuses the sign-in."""
    settings = _settings(tmp_path)
    _install(settings, cli)
    release = threading.Event()
    FakeEnvironment.script = _hold_login("https://example.test/sign-in\n", release)
    calls: list[str] = []
    for name in ("first", "second"):
        cli_login.start_cli_login(cli, settings, url_wait=0.2, on_signed_in=lambda name=name: calls.append(name))
    assert calls == []
    release.set()
    _wait_login(cli)
    assert calls == ["first"]


@pytest.mark.parametrize(
    "result",
    [ExecResult(exit_code=1), ExecResult(exit_code=0, timed_out=True), SandboxInfraError("time limit"), "no VM"],
    ids=["failed", "timed out", "VM error", "no VM"],
)
@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_sign_in_that_does_not_work_tells_nobody(tmp_path: Path, cli: Any, result: Any) -> None:
    """A failed or late sign-in runs no callback, also while an older login is still valid."""
    settings = _settings(tmp_path)
    home = _install(settings, cli)
    if cli == "claude":
        _write_claude_token(home)
        assert cli_login_folders.login_state(cli, settings)["status"] == "signed_in"

    def script(_env: FakeEnvironment, _command: str, _options: dict[str, Any]) -> ExecResult:
        """End the sign-in command with the test's result."""
        if isinstance(result, Exception):
            raise result
        return result

    FakeEnvironment.script = script
    FakeEnvironment.fail_start = result == "no VM"
    calls: list[str] = []
    cli_login.start_cli_login(cli, settings, url_wait=1, on_signed_in=lambda: calls.append("signed in"))
    _wait_login(cli)
    assert len(FakeEnvironment.instances) == 1
    assert calls == []


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_cancelled_sign_in_tells_nobody(tmp_path: Path, cli: Any) -> None:
    """A sign-out that cancels the running sign-in leaves its callback uncalled."""
    settings = _settings(tmp_path)
    _install(settings, cli)
    release = threading.Event()
    FakeEnvironment.script = _hold_login("https://example.test/sign-in\n", release)
    calls: list[str] = []
    cli_login.start_cli_login(cli, settings, url_wait=0.2, on_signed_in=lambda: calls.append("signed in"))
    task = cli_login_folders._logins[cli]["task"]
    FakeEnvironment.script = None
    cli_login.sign_out_cli(cli, settings)
    release.set()
    assert task.cancelled()
    assert calls == []


def test_claude_sign_in_uses_setup_token_and_keeps_the_token_in_the_vm() -> None:
    """The Claude sign-in runs setup-token, masks the token in the stream, and moves it into a 0600 file."""
    command = cli_login_folders._login_command("claude")
    assert "claude setup-token" in command
    assert "stty cols 2000" in command
    assert command.startswith("umask 077 && ")
    assert "| sed -u -E 's/sk-ant-[A-Za-z0-9_-]{20,}/[token]/g'" in command
    assert f"mv ~/.skynet/.token.tmp ~/{cli_login_folders.CLAUDE_TOKEN_FILE}" in command
    assert "rm -f ~/.skynet/setup.log" in command
    line = "Your OAuth token (valid for 1 year): sk-ant-oat01-" + "A1b2_C3-" * 10 + "\n"
    masked = re.sub(cli_login_folders._CLAUDE_TOKEN_PATTERN, "[token]", line)
    assert masked == "Your OAuth token (valid for 1 year): [token]\n"
    assert "setup-token" not in cli_login_folders._login_command("codex")


def test_codex_sign_in_returns_the_device_code(tmp_path: Path) -> None:
    """Codex's device flow gives the URL and the one-time code, and the login keeps tokens in a file."""
    settings = _settings(tmp_path)
    _install(settings, "codex")
    release = threading.Event()
    output = "Open https://auth.openai.com/codex/device\nEnter this one-time code: ABCD-12345\n"
    FakeEnvironment.script = _hold_login(output, release)
    answer = cli_login_folders.start_login("codex", settings)
    assert answer["url"] == "https://auth.openai.com/codex/device"
    assert answer["user_code"] == "ABCD-12345"
    command = FakeEnvironment.instances[0].commands[0][0]
    assert "cli_auth_credentials_store" in command
    assert "codex login --device-auth" in command


def test_sign_in_of_a_cli_that_is_not_installed_is_an_error(tmp_path: Path) -> None:
    """No binary means no VM and an error answer."""
    answer = cli_login_folders.start_login("claude", _settings(tmp_path), url_wait=1)
    assert answer == {"status": "error", "url": None, "user_code": None, "seconds_left": None}
    assert FakeEnvironment.instances == []


def test_code_goes_through_the_environment_not_the_command(tmp_path: Path) -> None:
    """The pasted code reaches the sign-in's input only as an environment value."""
    settings = _settings(tmp_path)
    _install(settings)
    release = threading.Event()
    FakeEnvironment.script = _hold_login("https://claude.ai/oauth\n", release)
    assert cli_login_folders.submit_login_code("claude", "abc#def") == {"status": "error"}
    cli_login_folders.start_login("claude", settings)
    assert cli_login_folders.submit_login_code("claude", "two\nlines") == {"status": "error"}
    assert cli_login_folders.submit_login_code("claude", "x" * 513) == {"status": "error"}
    assert cli_login_folders.submit_login_code("claude", "  abc#def  ") == {"status": "sent"}
    command, options = FakeEnvironment.instances[0].commands[-1]
    assert "abc#def" not in command
    assert options["env"] == {"SKYNET_LOGIN_CODE": "abc#def"}
    assert "/tmp/skynet-login-input" in command
    # Enter is its own write after the code: in one write the CLI reads it as part of a paste.
    assert 'sleep 1 && printf "\\r" >' in command


def test_claude_sign_out_stops_the_sign_in_and_deletes_the_token_file(tmp_path: Path) -> None:
    """Sign-out ends a running sign-in and its VM, then deletes the token file with no other VM."""
    settings = _settings(tmp_path)
    home = _install(settings)
    path = _write_claude_token(home)
    # An interrupted sign-in can leave the token in these two files.
    (home / ".skynet" / "setup.log").write_text(TOKEN, encoding="utf-8")
    (home / ".skynet" / ".token.tmp").write_text(TOKEN, encoding="utf-8")
    FakeEnvironment.script = _hold_login("https://claude.ai/oauth\n", threading.Event())
    cli_login_folders.start_login("claude", settings)
    assert cli_login.sign_out_cli("claude", settings) == {"status": "signed_out"}
    (login_vm,) = FakeEnvironment.instances
    assert login_vm.stopped
    assert list((home / ".skynet").iterdir()) == []
    assert not path.exists()


def test_codex_sign_out_runs_logout_then_the_status_check(tmp_path: Path) -> None:
    """Codex sign-out runs its logout and a status check, each in its own helper VM."""
    settings = _settings(tmp_path)
    _install(settings, "codex")
    FakeEnvironment.script = lambda _env, command, _options: 1 if command.startswith("codex login status") else 0
    assert cli_login_folders.sign_out("codex", settings) == {"status": "signed_out"}
    logout_vm, status_vm = FakeEnvironment.instances
    assert logout_vm.commands[0][0].startswith("codex logout")
    assert status_vm.commands[0][0].startswith("codex login status")


def test_sign_out_that_leaves_a_login_is_an_error(tmp_path: Path) -> None:
    """A status check that still finds a login after the logout reports error."""
    settings = _settings(tmp_path)
    home = _install(settings, "antigravity")
    token = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True)
    token.write_text("{}")
    assert cli_login_folders.sign_out("antigravity", settings) == {"status": "error"}
    assert FakeEnvironment.instances[0].commands[0][0].startswith("agy logout")


def test_codex_login_reads_only_the_refresh_times(tmp_path: Path) -> None:
    """The reader gives last_refresh and the access token's exp; other logins give the right defaults."""
    _write_codex_login(tmp_path, 1_767_225_600.0, 1_800_000_000.0)
    login = cli_login_folders._codex_login(tmp_path)
    assert login == cli_login_folders.CodexLogin(1_767_225_600.0, 1_800_000_000.0)
    assert TOKEN not in repr(login)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli_login_folders._codex_login(empty) is None
    (empty / ".codex").mkdir()
    (empty / ".codex" / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": TOKEN, "tokens": None}))
    api_key = cli_login_folders._codex_login(empty)
    assert api_key == cli_login_folders.CodexLogin(None, None)
    assert api_key is not None
    assert api_key.lasts(time.time(), 30 * DAY)
    (empty / ".codex" / "auth.json").write_text(json.dumps({"tokens": {"access_token": "not-a-jwt"}}))
    assert cli_login_folders._codex_login(empty) == cli_login_folders.CodexLogin(0.0, None)
    (empty / ".codex" / "auth.json").write_text(json.dumps({"tokens": {"access_token": _jwt(1_800_000_000.0)}}))
    assert cli_login_folders._codex_login(empty) == cli_login_folders.CodexLogin(0.0, 1_800_000_000.0)


def test_codex_login_lasts_only_when_codex_will_not_refresh_inside_the_sandbox() -> None:
    """A login lasts while neither the 8-day rule nor the access token's end falls inside the lifetime plus margin."""
    now = 1_800_000_000.0
    margin = cli_login_folders.COPY_MARGIN_SECONDS
    fresh = cli_login_folders.CodexLogin(now - DAY, now + 9 * DAY)
    assert fresh.lasts(now, 3600)
    assert not fresh.due(now, 3600)
    old = cli_login_folders.CodexLogin(now - 6 * DAY, now + 9 * DAY)
    assert old.lasts(now, 3600)
    assert old.due(now, 3600)
    ending = cli_login_folders.CodexLogin(now - DAY, now + 3600 + margin - 1)
    assert not ending.lasts(now, 3600)
    assert ending.due(now, 3600)
    near_eight_days = cli_login_folders.CodexLogin(now - 8 * DAY + 3600, now + 9 * DAY)
    assert not near_eight_days.lasts(now, 3600)


async def test_refresh_skips_a_login_that_is_not_due(tmp_path: Path) -> None:
    """A fresh Codex login, and every Claude Code or Antigravity login, starts no VM."""
    settings = _settings(tmp_path)
    now = time.time()
    _write_codex_login(_install(settings, "codex"), now - DAY, now + 9 * DAY)
    _write_claude_token(_install(settings))
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now) is False
    assert await cli_login_folders.refresh_if_due("claude", settings, now=now) is False
    assert await cli_login_folders.refresh_if_due("antigravity", settings, now=now) is False
    assert FakeEnvironment.instances == []
    assert cli_login_folders.REFRESHED_CLIS == ("codex",)


async def test_refresh_forces_only_last_refresh_and_runs_one_cheap_call(tmp_path: Path, caplog) -> None:
    """A due login gets last_refresh moved to the past, one helper VM call, and a new time; no token is logged."""
    caplog.set_level(logging.DEBUG)
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    path = _write_codex_login(home, now - 6 * DAY, now + 4 * DAY)
    seen: dict[str, Any] = {}

    def refresh(env: FakeEnvironment, command: str, _options: dict[str, Any]) -> int:
        """Check the forced time, then act like Codex that refreshes."""
        data = json.loads(path.read_text())
        seen["forced"] = data["last_refresh"]
        seen["tokens"] = data["tokens"]["refresh_token"]
        _write_codex_login(env.home, now + 1, now + 10 * DAY)
        return 0

    FakeEnvironment.script = refresh
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now) is True
    assert seen == {"forced": "2020-01-01T00:00:00Z", "tokens": TOKEN}
    (vm,) = FakeEnvironment.instances
    command = vm.commands[0][0]
    assert "codex exec" in command
    assert command.endswith(">/dev/null 2>&1")
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["codex"].login_hosts
    assert TOKEN not in command
    assert TOKEN not in caplog.text


async def test_refresh_that_does_not_renew_restores_the_time_and_waits(tmp_path: Path, caplog) -> None:
    """A failed refresh puts the old time back, logs no token, and the next try waits for the retry time."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    auth = _write_codex_login(home, now - 6 * DAY)
    before = auth.read_text()
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now) is False
    assert json.loads(auth.read_text()) == json.loads(before)
    assert _mode(auth) == 0o600
    assert [path.name for path in auth.parent.iterdir()] == ["auth.json"]
    assert "codex login refresh did not renew" in caplog.text
    assert TOKEN not in caplog.text
    assert len(FakeEnvironment.instances) == 1
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now + 60) is False
    assert len(FakeEnvironment.instances) == 1
    retry = now + cli_login_folders.REFRESH_RETRY_SECONDS + 1
    assert await cli_login_folders.refresh_if_due("codex", settings, now=retry) is False
    assert len(FakeEnvironment.instances) == 2


async def test_refresh_restores_the_time_when_the_vm_does_not_start(tmp_path: Path) -> None:
    """A helper VM that cannot boot leaves the login as it was, lets a copy that lasts open, and starts the back-off."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    path = _write_codex_login(home, now - 6 * DAY, now + 4 * DAY)
    before = path.read_text()
    FakeEnvironment.fail_start = True
    async with cli_login_folders.run_copy("codex", settings, lifetime_seconds=3600) as login:
        copied = (Path(login.mount.host_path) / ".codex" / "auth.json").read_text()
        assert json.loads(copied) == json.loads(before)
    assert json.loads(path.read_text()) == json.loads(before)
    assert "codex" in cli_login_folders._refresh_failed_at
    assert await cli_login_folders.refresh_if_due("codex", settings) is False
    assert len(FakeEnvironment.instances) == 1


async def test_run_copy_refreshes_a_login_that_would_refresh_inside_the_sandbox(tmp_path: Path) -> None:
    """An access token that ends inside the lifetime gets a host refresh before the copy, even in the long back-off."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    _write_codex_login(home, now - DAY, now + 1800)
    cli_login_folders._refresh_failed_at["codex"] = now - 120
    FakeEnvironment.script = lambda env, _c, _o: _write_codex_login(env.home, now + 5, now + 10 * DAY) and 0
    async with cli_login_folders.run_copy("codex", settings, lifetime_seconds=3600) as login:
        copied = cli_login_folders._codex_login(Path(login.mount.host_path))
    assert copied is not None
    assert copied.access_expires == pytest.approx(now + 10 * DAY)
    assert login.env == {}
    assert len(FakeEnvironment.instances) == 1


async def test_run_copy_refuses_a_login_that_cannot_last(tmp_path: Path) -> None:
    """When the refresh cannot renew a login that would refresh inside the sandbox, the run start fails clearly."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    _write_codex_login(home, now - DAY, now + 1800)
    with pytest.raises(cli_login_folders.LoginFolderError, match="Sign in to Codex again"):
        async with cli_login_folders.run_copy("codex", settings, lifetime_seconds=3600):
            pytest.fail("the copy must not open")
    assert len(FakeEnvironment.instances) == 1
    copies = Path(settings.local_state_dir) / "cli-login-copies"
    assert list(copies.iterdir()) == []


async def test_the_lock_refuses_a_second_event_loop(tmp_path: Path) -> None:
    """A vendor lock made on one loop refuses a caller on another loop with a clear error."""
    _install(_settings(tmp_path))
    cli_login_folders.login_state("claude", _settings(tmp_path))
    with pytest.raises(cli_login_folders.LoginFolderError, match="bridge loop"):
        cli_login_folders._lock("claude")


async def test_run_copy_waits_for_the_lock_and_deletes_the_copy(tmp_path: Path) -> None:
    """A Codex run copy waits for a sign-in or refresh, is private, holds the login, and goes away at the end."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    _write_codex_login(home, now - DAY, now + 9 * DAY)
    lock = cli_login_folders._lock("codex")
    await lock.acquire()
    mounts: list[HostMount] = []

    async def use() -> None:
        """Open a copy and keep its mount."""
        async with cli_login_folders.run_copy("codex", settings) as login:
            mounts.append(login.mount)
            copy = Path(login.mount.host_path)
            assert _mode(copy) == 0o700
            assert (copy / ".codex" / "auth.json").read_text() == (home / ".codex" / "auth.json").read_text()
            assert (copy / ".local" / "bin" / "codex").is_symlink()

    task = asyncio.create_task(use())
    await asyncio.sleep(0.05)
    assert mounts == []
    copies = Path(settings.local_state_dir) / "cli-login-copies"
    assert not copies.exists() or not any(copies.iterdir())
    lock.release()
    await task
    assert mounts[0].guest_path == "/home/user"
    assert Path(mounts[0].host_path).parent == copies
    assert mounts[0].host_path not in {str(path) for path in copies.iterdir()}
    assert (home / ".codex" / "auth.json").exists()


async def test_claude_run_copy_gets_the_token_only_as_env(tmp_path: Path) -> None:
    """A Claude Code copy waits for the lock, has no token file and no stored login, and hides the token."""
    settings = _settings(tmp_path)
    home = _install(settings)
    _write_claude_token(home)
    (home / ".claude").mkdir()
    (home / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
    (home / ".claude.json").write_text("{}", encoding="utf-8")
    lock = cli_login_folders._lock("claude")
    await lock.acquire()
    logins: list[cli_login_folders.RunLogin] = []

    async def use() -> None:
        """Open a copy and check what it holds."""
        async with cli_login_folders.run_copy("claude", settings, lifetime_seconds=3600) as login:
            logins.append(login)
            copy = Path(login.mount.host_path)
            assert not (copy / ".skynet").exists()
            assert not (copy / ".claude" / ".credentials.json").exists()
            assert (copy / ".claude.json").exists()

    task = asyncio.create_task(use())
    await asyncio.sleep(0.05)
    assert logins == []
    lock.release()
    await task
    assert logins[0].env == {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}
    assert TOKEN not in repr(logins[0])
    assert (home / cli_login_folders.CLAUDE_TOKEN_FILE).exists()
    assert FakeEnvironment.instances == []


async def test_claude_run_copy_without_a_token_asks_to_sign_in_again(tmp_path: Path) -> None:
    """A Claude Code master with no token gives a clear error and no copy."""
    settings = _settings(tmp_path)
    _install(settings)
    with pytest.raises(cli_login_folders.LoginFolderError, match="Sign in to Claude Code again"):
        async with cli_login_folders.run_copy("claude", settings):
            pytest.fail("the copy must not open")


def test_sweep_deletes_only_copies_of_dead_backends(tmp_path: Path) -> None:
    """Copies whose backend pid no longer runs go; this backend's copies stay."""
    settings = _settings(tmp_path)
    copies = Path(settings.local_state_dir) / "cli-login-copies"
    mine = copies / f"claude-{os.getpid()}-abc"
    dead = copies / "codex-999999-abc"
    mine.mkdir(parents=True)
    dead.mkdir()
    assert cli_login_folders.sweep_copies(settings) == 1
    assert mine.exists()
    assert not dead.exists()


def test_delete_stops_the_sign_in_and_removes_the_master(tmp_path: Path) -> None:
    """Deleting a login folder ends a running sign-in and removes the CLI and its login."""
    settings = _settings(tmp_path)
    home = _install(settings)
    _write_claude_token(home)
    FakeEnvironment.script = _hold_login("https://claude.ai/oauth\n", threading.Event())
    cli_login_folders.start_login("claude", settings)
    assert cli_login_folders.delete_login_folder("claude", settings) == {"status": "not_installed"}
    assert FakeEnvironment.instances[0].stopped
    assert not (home / ".skynet").exists()
    assert cli_login_folders.login_state("claude", settings) == {"status": "not_installed"}


async def test_a_failed_copy_leaves_no_partial_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy that fails half way is deleted, so no partial login stays on disk."""
    settings = _settings(tmp_path)
    _write_claude_token(_install(settings))

    def broken_copy(source: Path, target: Path) -> None:
        """Write part of the copy, then fail like a full disk."""
        target.mkdir()
        (target / "partial").write_text("x", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(cli_login_folders, "_copy_tree", broken_copy)
    with pytest.raises(OSError, match="disk full"):
        async with cli_login_folders.run_copy("claude", settings):
            pytest.fail("the copy must not open")
    copies = Path(settings.local_state_dir) / "cli-login-copies"
    assert list(copies.iterdir()) == []


def _outside(tmp_path: Path) -> Path:
    """Make a host folder outside the master with a file that must stay as it is.

    Args:
        tmp_path: The test folder.

    Returns:
        The folder, holding ``auth.json`` and ``claude-oauth-token`` with mode 0644.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    for name in ("auth.json", "claude-oauth-token", ".credentials.json"):
        (outside / name).write_text('{"last_refresh": "2025-01-01T00:00:00Z"}', encoding="utf-8")
        (outside / name).chmod(0o644)
    return outside


@pytest.mark.parametrize("where", ["file", "parent"])
async def test_refresh_follows_no_symlink_that_a_vm_planted(tmp_path: Path, where: str) -> None:
    """A link at auth.json or at .codex makes the refresher stop; the host file outside stays as it was."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    outside = _outside(tmp_path)
    if where == "file":
        (home / ".codex").mkdir()
        (home / ".codex" / "auth.json").symlink_to(outside / "auth.json")
    else:
        (home / ".codex").symlink_to(outside)
    before = (outside / "auth.json").read_text()
    assert cli_login_folders._codex_login(home) is None
    with pytest.raises(OSError):
        cli_login_folders._swap_expiry("codex", home, "2020-01-01T00:00:00Z")
    assert await cli_login_folders.refresh_if_due("codex", settings) is False
    with pytest.raises(cli_login_folders.LoginFolderError, match="Sign in to Codex again"):
        async with cli_login_folders.run_copy("codex", settings):
            pytest.fail("the copy must not open")
    assert (outside / "auth.json").read_text() == before
    assert sorted(path.name for path in outside.iterdir()) == [".credentials.json", "auth.json", "claude-oauth-token"]
    assert FakeEnvironment.instances == []


@pytest.mark.parametrize("where", ["file", "parent"])
async def test_claude_token_follows_no_symlink_that_a_vm_planted(tmp_path: Path, where: str) -> None:
    """Read a link at the token file or its folder as signed out.

    The host never reads or chmods the link target, and sign-out keeps the target.
    """
    settings = _settings(tmp_path)
    home = _install(settings)
    outside = _outside(tmp_path)
    if where == "file":
        (home / ".skynet").mkdir()
        (home / cli_login_folders.CLAUDE_TOKEN_FILE).symlink_to(outside / "claude-oauth-token")
    else:
        (home / ".skynet").symlink_to(outside)
    assert cli_login_folders._claude_token_time(home) is None
    with pytest.raises(cli_login_folders.LoginFolderError, match="Sign in to Claude Code again"):
        async with cli_login_folders.run_copy("claude", settings):
            pytest.fail("the copy must not open")
    assert cli_login_folders.sign_out("claude", settings) == {"status": "signed_out"}
    assert _mode(outside / "claude-oauth-token") == 0o644
    assert (outside / "claude-oauth-token").exists()


def test_install_check_follows_no_parent_symlink(tmp_path: Path) -> None:
    """A planted .local link to a host folder that holds bin/claude does not count as installed."""
    settings = _settings(tmp_path)
    home = cli_login_folders.master_dir("claude", settings)
    outside = tmp_path / "outside"
    (outside / "bin").mkdir(parents=True)
    (outside / "bin" / "claude").write_text("", encoding="utf-8")
    (home / ".local").symlink_to(outside)
    assert cli_login_folders.is_installed("claude", settings) is False
    assert cli_login_folders.uses_login_folder("claude", settings) is False


def test_install_check_follows_the_codex_links_as_the_vm_sees_them(tmp_path: Path) -> None:
    """The Codex installer's two absolute links resolve inside the master, so Codex counts as installed."""
    settings = _settings(tmp_path)
    home = cli_login_folders.master_dir("codex", settings)
    standalone = home / ".codex" / "packages" / "standalone"
    _program(standalone / "releases" / "0.177.4" / "bin" / "codex")
    (standalone / "current").symlink_to("/home/user/.codex/packages/standalone/releases/0.177.4")
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "codex").symlink_to("/home/user/.codex/packages/standalone/current/bin/codex")
    assert cli_login_folders.is_installed("codex", settings) is True


@pytest.mark.parametrize(
    "broken",
    ["dangling", "empty", "not_executable", "folder", "loop", "outside", "dotdot", "file/..", "file/.", "file/"],
)
def test_a_broken_binary_reads_as_not_installed_even_with_a_token(tmp_path: Path, broken: str) -> None:
    """A binary that cannot run reads as not_installed, so the app offers the install again.

    Claude Code with a token file is the case that read as signed in before,
    and its first run then failed. The check starts no VM.
    """
    settings = _settings(tmp_path)
    home = _install(settings)
    _write_claude_token(home)
    target = home / ".local" / "share" / "claude" / "versions" / "1.0.0"
    link = home / ".local" / "bin" / "claude"
    if broken == "dangling":
        target.unlink()
    elif broken == "empty":
        target.write_text("", encoding="utf-8")
    elif broken == "not_executable":
        target.chmod(0o644)
    elif broken == "folder":
        target.unlink()
        target.mkdir()
    else:
        link.unlink()
        if broken == "loop":
            link.symlink_to("/home/user/.local/bin/claude")
        elif broken == "outside":
            # The host file exists, but the VM sees another path; the host must not follow it.
            link.symlink_to(_program(tmp_path / "host-claude"))
        elif broken.startswith("file/"):
            # The VM fails these with ENOTDIR, because 1.0.0 is a file.
            link.symlink_to(f"/home/user/.local/share/claude/versions/1.0.0/{broken.removeprefix('file/')}")
        else:
            link.symlink_to("../../../outside/claude")
    assert cli_login_folders.is_installed("claude", settings) is False
    assert cli_login_folders.login_state("claude", settings) == {"status": "not_installed"}
    assert FakeEnvironment.instances == []


async def test_copy_keeps_planted_links_as_links_and_cleans_none_outside(tmp_path: Path) -> None:
    """The copy holds a planted link as a link, never the host file, and its cleanup deletes nothing outside."""
    settings = _settings(tmp_path)
    home = _install(settings)
    _write_claude_token(home)
    outside = _outside(tmp_path)
    (home / "leak").symlink_to(outside / "auth.json")
    (home / ".claude").symlink_to(outside)
    async with cli_login_folders.run_copy("claude", settings) as login:
        copy = Path(login.mount.host_path)
        assert (copy / "leak").is_symlink()
        assert (copy / "leak").readlink() == outside / "auth.json"
    assert (outside / ".credentials.json").exists()
    assert (outside / "auth.json").exists()


async def test_refresh_adds_a_missing_last_refresh_and_removes_it_after_a_failure(tmp_path: Path) -> None:
    """A login with tokens but no last_refresh is due; a failed refresh leaves the file with no new key."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    path = _write_codex_login(home, None, now + 9 * DAY)
    before = json.loads(path.read_text())
    seen: list[str] = []
    FakeEnvironment.script = lambda _env, _command, _options: (
        seen.append(json.loads(path.read_text())["last_refresh"]) or 0
    )
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now) is False
    assert seen == ["2020-01-01T00:00:00Z"]
    assert json.loads(path.read_text()) == before


async def test_a_login_that_cannot_last_still_waits_a_minute_between_refresh_vms(tmp_path: Path) -> None:
    """Run starts right after a failed refresh fail at once and boot no second helper VM."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    now = time.time()
    _write_codex_login(home, now - DAY, now + 1800)
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now, lifetime_seconds=3600) is False
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now + 30, lifetime_seconds=3600) is False
    assert len(FakeEnvironment.instances) == 1
    later = now + cli_login_folders._REFRESH_MIN_RETRY_SECONDS + 1
    assert await cli_login_folders.refresh_if_due("codex", settings, now=later, lifetime_seconds=3600) is False
    assert len(FakeEnvironment.instances) == 2


@pytest.mark.parametrize("cli", ["codex", "claude"])
def test_a_planted_fifo_does_not_block_the_host(tmp_path: Path, cli: str) -> None:
    """A FIFO at auth.json or at the token file reads as no login, and no read waits on it."""
    settings = _settings(tmp_path)
    home = _install(settings, cli)
    relative = ".codex/auth.json" if cli == "codex" else cli_login_folders.CLAUDE_TOKEN_FILE
    (home / relative).parent.mkdir(parents=True)
    os.mkfifo(home / relative)
    assert cli_login_folders._codex_login(home) is None
    assert cli_login_folders._claude_token_time(home) is None
    with pytest.raises(OSError, match="not a small regular file"):
        cli_login_folders._read_in(home, relative)
    if cli == "codex":
        with pytest.raises(OSError, match="not a small regular file"):
            cli_login_folders._swap_expiry("codex", home, "2020-01-01T00:00:00Z")


def test_a_large_login_file_is_not_read(tmp_path: Path) -> None:
    """A login file over the size limit is refused before any read."""
    (tmp_path / ".codex").mkdir()
    with (tmp_path / ".codex" / "auth.json").open("wb") as handle:
        handle.truncate(cli_login_folders._MAX_LOGIN_FILE_BYTES + 1)
    with pytest.raises(OSError, match="not a small regular file"):
        cli_login_folders._read_in(tmp_path, ".codex/auth.json")


async def test_a_lock_of_a_closed_loop_is_replaced() -> None:
    """After the bridge restarts on a new loop, the vendor lock works on the new loop."""
    old = asyncio.new_event_loop()
    old.close()
    cli_login_folders._locks["codex"] = (old, asyncio.Lock())
    lock = cli_login_folders._lock("codex")
    assert cli_login_folders._locks["codex"] == (asyncio.get_running_loop(), lock)


def test_a_failed_cp_raises_an_os_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cp that fails reaches the caller as an OSError with its message."""
    source = tmp_path / "source"
    source.mkdir()

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Act like cp on a full disk."""
        raise subprocess.CalledProcessError(1, "cp", stderr=b"No space left on device")

    monkeypatch.setattr(cli_login_folders.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(cli_login_folders.subprocess, "run", fail)
    with pytest.raises(OSError, match="No space left on device"):
        cli_login_folders._copy_tree(source, tmp_path / "target")


def test_read_with_login_gives_claude_its_token_only_as_env(tmp_path: Path) -> None:
    """A usage read runs as root in a helper VM that reaches only the sign-in hosts, with the token in env only."""
    settings = _settings(tmp_path)
    _write_claude_token(_install(settings))
    FakeEnvironment.script = lambda *_: ExecResult(exit_code=0, stdout="usage")
    result = cli_login_folders.read_with_login("claude", settings, "claude usage", seconds=5, env={"EXTRA": "1"})
    assert result is not None
    assert result.stdout == "usage"
    (vm,) = FakeEnvironment.instances
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["claude"].login_hosts
    _wait_until(lambda: vm.stopped)
    ((command, options),) = vm.commands
    assert command == "claude usage"
    assert TOKEN not in command
    assert options["env"] == {"EXTRA": "1", "CLAUDE_CODE_OAUTH_TOKEN": TOKEN}
    assert options["sudo"] is True


def _wait_until(done: Callable[[], bool]) -> None:
    """Wait up to 5 s for a background step, such as a read's VM removal, to end.

    Args:
        done: Return ``True`` once the step ended.
    """
    deadline = time.monotonic() + 5
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_read_with_login_returns_before_the_vm_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A usage read gives its result at once and removes its VM in the background, not on the user's wait."""
    settings = _settings(tmp_path)
    _install(settings, "codex")
    release = threading.Event()

    async def slow_stop(self: FakeEnvironment) -> None:
        """Stop only after the test lets it, like a slow VM removal."""
        await asyncio.to_thread(release.wait, 5)
        self.stopped = True

    monkeypatch.setattr(FakeEnvironment, "stop", slow_stop)
    FakeEnvironment.script = lambda *_: ExecResult(exit_code=0, stdout="usage")
    result = cli_login_folders.read_with_login("codex", settings, "codex usage", seconds=5)
    assert result is not None
    assert result.stdout == "usage"
    (vm,) = FakeEnvironment.instances
    assert not vm.stopped
    release.set()
    _wait_until(lambda: vm.stopped)


def test_read_with_login_skips_a_cli_outside_its_login_folder(tmp_path: Path) -> None:
    """A CLI that is not installed in its login folder gets no read and no VM."""
    settings = _settings(tmp_path)
    assert cli_login_folders.read_with_login("codex", settings, "codex usage", seconds=5) is None
    assert FakeEnvironment.instances == []


def test_read_with_login_asks_for_a_new_claude_sign_in_without_a_token(tmp_path: Path) -> None:
    """Claude Code with no token file raises, so the usage bar asks the user to sign in again."""
    settings = _settings(tmp_path)
    _install(settings)
    with pytest.raises(cli_login_folders.LoginFolderError):
        cli_login_folders.read_with_login("claude", settings, "claude usage", seconds=5)
    assert FakeEnvironment.instances == []


def test_read_with_login_gives_none_when_the_vm_does_not_start(tmp_path: Path) -> None:
    """A helper VM that cannot start gives no result, not an error."""
    settings = _settings(tmp_path)
    _install(settings, "codex")
    FakeEnvironment.fail_start = True
    assert cli_login_folders.read_with_login("codex", settings, "codex usage", seconds=5) is None


async def test_read_with_login_does_not_wait_for_a_held_lock(tmp_path: Path) -> None:
    """While a sign-in holds the vendor lock, a usage read gives no result and starts no VM."""
    settings = _settings(tmp_path)
    _install(settings, "codex")
    lock = cli_login_folders._lock("codex")
    await lock.acquire()
    try:
        # A read that waits for the lock would hang; the time limit turns that into a failure.
        read = cli_login_folders._read_with_login("codex", settings, "codex usage", 5, None)
        assert await asyncio.wait_for(read, timeout=2) is None
    finally:
        lock.release()
    assert FakeEnvironment.instances == []


def test_a_login_change_tells_each_listener(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sign-out calls each listener, and the usage bars clear their quota cache through one."""
    assert cli_quota.clear_quota_cache in cli_login_folders.login_change_listeners
    calls: list[str] = []
    monkeypatch.setattr(cli_login_folders, "login_change_listeners", [lambda: calls.append("changed")])
    settings = _settings(tmp_path)
    _write_claude_token(_install(settings))
    assert cli_login_folders.sign_out("claude", settings) == {"status": "signed_out"}
    assert calls == ["changed"]
