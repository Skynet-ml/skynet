"""Tests for the CLI login folders and their helper VMs, with a fake Apple container environment."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ...config import Settings
from ...sandbox.environment import ExecResult
from ...sandbox.errors import SandboxInfraError
from ...sandbox.resources import HostMount
from .. import cli_login, cli_login_folders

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
    # Like the real installers: an absolute link that resolves only inside the VM.
    binary.unlink(missing_ok=True)
    binary.symlink_to(f"/home/user/.local/share/{cli}/versions/1.0.0")
    return home


def _write_claude_login(home: Path, expires_ms: int) -> Path:
    """Write a Claude Code credentials file with fake token values.

    Args:
        home: The login folder.
        expires_ms: ``claudeAiOauth.expiresAt``.

    Returns:
        The file path.
    """
    path = home / ".claude" / ".credentials.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"claudeAiOauth": {"accessToken": TOKEN, "refreshToken": TOKEN, "expiresAt": expires_ms}}
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)
    return path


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
    assert cli_login_folders.login_state("claude", _settings(tmp_path)) == {"status": "not_installed"}
    assert FakeEnvironment.instances == []


@pytest.mark.parametrize(("exit_code", "status"), [(0, "signed_in"), (1, "signed_out")])
def test_state_runs_the_status_command_offline_on_the_master(tmp_path: Path, exit_code: int, status: str) -> None:
    """The status check runs in a helper VM with no network that mounts the master at /home/user."""
    settings = _settings(tmp_path)
    home = _install(settings)
    FakeEnvironment.script = lambda _env, _command, _options: exit_code
    assert cli_login_folders.login_state("claude", settings) == {"status": status}
    (vm,) = FakeEnvironment.instances
    assert vm.spec.mounts == (HostMount(str(home), "/home/user"),)
    assert vm.spec.network_disabled is True
    assert vm.spec.allowed_hosts == ()
    assert vm.image == "skynet-local-sandbox:test"
    assert vm.container_bin == "/fake/container"
    assert vm.started
    assert vm.stopped
    command, options = vm.commands[0]
    assert command.startswith("claude auth status")
    assert command.endswith(">/dev/null 2>&1")
    assert options["sudo"] is True
    assert options["cwd"] == "/home/user"


def test_every_route_refuses_without_the_apple_container_image(tmp_path: Path) -> None:
    """Docker mode or a missing image gives error and starts no VM."""
    for settings in (
        _settings(tmp_path, local_sandbox_provider="docker", local_sandbox_image=""),
        _settings(tmp_path, local_sandbox_image=""),
    ):
        _install(settings)
        assert cli_login_folders.login_state("claude", settings) == {"status": "error"}
        assert cli_login_folders.install_cli("claude", settings) == {"status": "error"}
        assert cli_login_folders.start_login("claude", settings, url_wait=1)["status"] == "error"
        assert cli_login_folders.sign_out("claude", settings) == {"status": "error"}
        assert cli_login_folders.submit_login_code("claude", "x") == {"status": "error"}
    assert FakeEnvironment.instances == []


def test_a_state_folder_the_mount_cannot_carry_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A spec the provider refuses, such as a path with a comma, gives error and no exception."""
    settings = _settings(tmp_path, local_state_dir=str(tmp_path / "a,b"))
    _install(settings)
    monkeypatch.setattr(cli_login_folders, "environment_factory", cli_login_folders.AppleContainerEnvironment)
    assert cli_login_folders.login_state("claude", settings) == {"status": "error"}


def test_sign_in_goes_to_the_login_folder_only_when_the_cli_is_installed_there(tmp_path: Path) -> None:
    """The host CLI path stays until the setup step installs the CLI in its login folder."""
    settings = _settings(tmp_path)
    assert cli_login_folders.uses_login_folder("claude", settings) is False
    _install(settings)
    assert cli_login_folders.uses_login_folder("claude", settings) is True
    assert cli_login_folders.uses_login_folder("codex", settings) is False
    docker = _settings(tmp_path, local_sandbox_provider="docker", local_sandbox_image="")
    assert cli_login_folders.uses_login_folder("claude", docker) is False


def test_install_reaches_only_the_installer_hosts(tmp_path: Path) -> None:
    """The installer runs with an allowlist of the vendor's installer hosts and must leave the binary."""
    settings = _settings(tmp_path)

    def install(env: FakeEnvironment, _command: str, _options: dict[str, Any]) -> int:
        """Act like the installer: write the binary into the mounted home."""
        (env.home / ".local" / "bin").mkdir(parents=True)
        (env.home / ".local" / "bin" / "agy").write_text("", encoding="utf-8")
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
    try:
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
        command, options = vm.commands[0]
        assert "claude auth login --claudeai" in command
        assert "stty cols 2000" in command
        assert options["sudo"] is True
        assert options["timeout_sec"] == cli_login_folders.LOGIN_SECONDS
    finally:
        release.set()


def test_codex_sign_in_returns_the_device_code(tmp_path: Path) -> None:
    """Codex's device flow gives the URL and the one-time code, and the login keeps tokens in a file."""
    settings = _settings(tmp_path)
    _install(settings, "codex")
    release = threading.Event()
    output = "Open https://auth.openai.com/codex/device\nEnter this one-time code: ABCD-12345\n"
    FakeEnvironment.script = _hold_login(output, release)
    try:
        answer = cli_login_folders.start_login("codex", settings)
        assert answer["url"] == "https://auth.openai.com/codex/device"
        assert answer["user_code"] == "ABCD-12345"
        command = FakeEnvironment.instances[0].commands[0][0]
        assert "cli_auth_credentials_store" in command
        assert "codex login --device-auth" in command
    finally:
        release.set()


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
    try:
        assert cli_login_folders.submit_login_code("claude", "abc#def") == {"status": "error"}
        cli_login_folders.start_login("claude", settings)
        assert cli_login_folders.submit_login_code("claude", "two\nlines") == {"status": "error"}
        assert cli_login_folders.submit_login_code("claude", "x" * 513) == {"status": "error"}
        assert cli_login_folders.submit_login_code("claude", "  abc#def  ") == {"status": "sent"}
        command, options = FakeEnvironment.instances[0].commands[-1]
        assert "abc#def" not in command
        assert options["env"] == {"SKYNET_LOGIN_CODE": "abc#def"}
        assert "/tmp/skynet-login-input" in command
    finally:
        release.set()


def test_sign_out_stops_the_sign_in_and_checks_the_status(tmp_path: Path) -> None:
    """Sign-out ends a running sign-in and its VM, then runs logout and a status check."""
    settings = _settings(tmp_path)
    _install(settings)
    release = threading.Event()
    hold = _hold_login("https://claude.ai/oauth\n", release)

    async def script(env: FakeEnvironment, command: str, options: dict[str, Any]) -> int:
        """Hold the sign-in; say signed out to the status check."""
        if command.startswith("claude auth status"):
            return 1
        return await hold(env, command, options)

    FakeEnvironment.script = script
    cli_login_folders.start_login("claude", settings)
    assert cli_login.sign_out_cli("claude", settings) == {"status": "signed_out"}
    login_vm, logout_vm, status_vm = FakeEnvironment.instances
    assert login_vm.stopped
    assert logout_vm.commands[0][0].startswith("claude auth logout")
    assert status_vm.commands[0][0].startswith("claude auth status")


def test_sign_out_that_leaves_a_login_is_an_error(tmp_path: Path) -> None:
    """A status check that still finds a login after the logout reports error."""
    settings = _settings(tmp_path)
    _install(settings, "antigravity")
    assert cli_login_folders.sign_out("antigravity", settings) == {"status": "error"}
    assert "agy acp" in FakeEnvironment.instances[0].commands[0][0]


def test_expiry_readers_read_only_the_expiry_field(tmp_path: Path) -> None:
    """Claude gives expiresAt in seconds, Codex last_refresh plus 8 days; a missing or odd field gives None."""
    _write_claude_login(tmp_path, 1_800_000_000_000)
    assert cli_login_folders._claude_expiry(tmp_path) == 1_800_000_000.0
    codex = tmp_path / ".codex" / "auth.json"
    codex.parent.mkdir()
    codex.write_text(json.dumps({"tokens": {"access_token": TOKEN}, "last_refresh": "2026-01-01T00:00:00Z"}))
    assert cli_login_folders._codex_expiry(tmp_path) == pytest.approx(1767225600.0 + 8 * 86400)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli_login_folders._claude_expiry(empty) is None
    assert cli_login_folders._codex_expiry(empty) is None
    _write_claude_login(empty, 0)
    (empty / ".claude" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"expiresAt": True}}))
    assert cli_login_folders._claude_expiry(empty) is None
    assert "antigravity" not in cli_login_folders.EXPIRY_READERS


async def test_refresh_skips_a_token_that_is_not_due(tmp_path: Path) -> None:
    """A token that expires after the lead time starts no VM."""
    settings = _settings(tmp_path)
    home = _install(settings)
    now = time.time()
    _write_claude_login(home, int((now + cli_login_folders.REFRESH_LEAD_SECONDS + 600) * 1000))
    assert await cli_login_folders.refresh_if_due("claude", settings, now=now) is False
    assert await cli_login_folders.refresh_if_due("antigravity", settings, now=now) is False
    assert FakeEnvironment.instances == []


async def test_refresh_forces_only_the_expiry_and_runs_one_cheap_call(tmp_path: Path, caplog) -> None:
    """A due token gets its expiry moved to the past, one helper VM call, and a new expiry; no token is logged."""
    caplog.set_level(logging.DEBUG)
    settings = _settings(tmp_path)
    home = _install(settings)
    now = time.time()
    path = _write_claude_login(home, int((now + 60) * 1000))
    seen: dict[str, Any] = {}

    def refresh(env: FakeEnvironment, command: str, _options: dict[str, Any]) -> int:
        """Check the forced expiry, then act like the CLI that refreshes."""
        data = json.loads(path.read_text())
        seen["forced"] = data["claudeAiOauth"]["expiresAt"]
        seen["tokens"] = (data["claudeAiOauth"]["accessToken"], data["claudeAiOauth"]["refreshToken"])
        _write_claude_login(env.home, int((now + 8 * 3600) * 1000))
        return 0

    FakeEnvironment.script = refresh
    assert await cli_login_folders.refresh_if_due("claude", settings, now=now) is True
    assert seen["forced"] < now * 1000
    assert seen["tokens"] == (TOKEN, TOKEN)
    (vm,) = FakeEnvironment.instances
    command = vm.commands[0][0]
    assert "claude -p" in command
    assert command.endswith(">/dev/null 2>&1")
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["claude"].login_hosts
    assert TOKEN not in command
    assert TOKEN not in caplog.text


async def test_refresh_that_does_not_renew_restores_the_expiry_and_waits(tmp_path: Path, caplog) -> None:
    """A failed refresh puts the old expiry back, logs no token, and the next try waits for the retry time."""
    settings = _settings(tmp_path)
    home = _install(settings, "codex")
    auth = home / ".codex" / "auth.json"
    auth.parent.mkdir()
    auth.write_text(json.dumps({"tokens": {"refresh_token": TOKEN}, "last_refresh": "2025-01-01T00:00:00Z"}))
    auth.chmod(0o600)
    now = time.time()
    assert await cli_login_folders.refresh_if_due("codex", settings, now=now) is False
    assert json.loads(auth.read_text()) == {"tokens": {"refresh_token": TOKEN}, "last_refresh": "2025-01-01T00:00:00Z"}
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


async def test_refresh_restores_the_expiry_when_the_vm_does_not_start(tmp_path: Path) -> None:
    """A helper VM that cannot boot leaves the expiry as it was, lets the run copy open, and starts the back-off."""
    settings = _settings(tmp_path)
    home = _install(settings)
    expires = int((time.time() + 60) * 1000)
    path = _write_claude_login(home, expires)
    FakeEnvironment.fail_start = True
    async with cli_login_folders.run_copy("claude", settings) as mount:
        copied = json.loads((Path(mount.host_path) / ".claude" / ".credentials.json").read_text())
    assert copied["claudeAiOauth"]["expiresAt"] == expires
    assert json.loads(path.read_text())["claudeAiOauth"]["expiresAt"] == expires
    assert "claude" in cli_login_folders._refresh_failed_at
    assert await cli_login_folders.refresh_if_due("claude", settings) is False
    assert len(FakeEnvironment.instances) == 1


async def test_the_lock_refuses_a_second_event_loop(tmp_path: Path) -> None:
    """A vendor lock made on one loop refuses a caller on another loop with a clear error."""
    _install(_settings(tmp_path))
    cli_login_folders.login_state("claude", _settings(tmp_path))
    with pytest.raises(cli_login_folders.LoginFolderError, match="bridge loop"):
        cli_login_folders._lock("claude")


async def test_run_copy_waits_for_the_lock_and_deletes_the_copy(tmp_path: Path) -> None:
    """A run copy waits for a sign-in or refresh, is private, holds the login, and goes away at the end."""
    settings = _settings(tmp_path)
    home = _install(settings)
    _write_claude_login(home, int((time.time() + 86400) * 1000))
    lock = cli_login_folders._lock("claude")
    await lock.acquire()
    mounts: list[HostMount] = []

    async def use() -> None:
        """Open a copy and keep its mount."""
        async with cli_login_folders.run_copy("claude", settings) as mount:
            mounts.append(mount)
            copy = Path(mount.host_path)
            assert _mode(copy) == 0o700
            assert (copy / ".claude" / ".credentials.json").read_text() == (
                home / ".claude" / ".credentials.json"
            ).read_text()
            assert (copy / ".local" / "bin" / "claude").is_symlink()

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
    assert (home / ".claude" / ".credentials.json").exists()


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
    _write_claude_login(home, 0)
    release = threading.Event()
    FakeEnvironment.script = _hold_login("https://claude.ai/oauth\n", release)
    cli_login_folders.start_login("claude", settings)
    assert cli_login_folders.delete_login_folder("claude", settings) == {"status": "not_installed"}
    assert FakeEnvironment.instances[0].stopped
    assert not (home / ".claude").exists()
    assert cli_login_folders.login_state("claude", settings) == {"status": "not_installed"}
    release.set()


async def test_a_failed_copy_leaves_no_partial_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy that fails half way is deleted, so no partial login stays on disk."""
    settings = _settings(tmp_path)
    _install(settings)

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


async def test_run_copy_refreshes_a_token_that_would_expire_inside_the_sandbox(tmp_path: Path) -> None:
    """A token valid past the lead time but not past the sandbox's lifetime gets a host refresh before the copy."""
    settings = _settings(tmp_path)
    home = _install(settings)
    now = time.time()
    _write_claude_login(home, int((now + cli_login_folders.REFRESH_LEAD_SECONDS + 600) * 1000))
    fresh = int((now + 8 * 3600) * 1000)
    FakeEnvironment.script = lambda env, _c, _o: _write_claude_login(env.home, fresh) and 0
    async with cli_login_folders.run_copy("claude", settings, lifetime_seconds=3600) as mount:
        copied = json.loads((Path(mount.host_path) / ".claude" / ".credentials.json").read_text())
    assert copied["claudeAiOauth"]["expiresAt"] == fresh
    assert len(FakeEnvironment.instances) == 1
