"""Tests for the Claude Code harness: the login-folder sign-in, the run command and its refusals."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest

from core.config import Settings
from core.exceptions import ServiceError
from core.local import cli_login_folders
from core.local.cli_login_folders import RunLogin
from core.models.blackbox import BLACKBOX_HARNESS_CLAUDE_CODE, BlackboxProposer
from core.sandbox.resources import HostMount

from .. import sandbox_broker
from ..harness import GatewayConfig, harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.base import ENV_HARNESS_DIR
from ..harnesses.claude_code import GUEST_HOME, MCP_CONFIG_FILE, SPEC
from ..sandbox_broker import SandboxBroker
from ..service import _check_proposer_effort
from .test_sandbox_broker import IMAGE, FakeRuntime

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")
# A stand-in ``claude`` binary: it records its home folder, its arguments and the names of the credential
# variables it can see, prints an answer and calls no model.
_FAKE_CLAUDE = """#!/bin/sh
printf '%s\\n' "$HOME" > "$RECORD/home"
printf '%s\\n' "$@" > "$RECORD/args"
env | cut -d= -f1 | grep -E 'KEY|TOKEN|ANTHROPIC|CLAUDE_CODE_USE' > "$RECORD/secret_names"
[ -n "${EXPECTED_LOGIN-}" ] && [ "${CLAUDE_CODE_OAUTH_TOKEN-}" = "$EXPECTED_LOGIN" ] && touch "$RECORD/login_matches"
echo done
"""


def _box(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """Make a box-like workspace, task file and stand-in login folder with a ``claude`` binary.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The env a proposer step gives its entry, and the stand-in guest home.
    """
    workspace, record = tmp_path / "repo", tmp_path / "record"
    home = tmp_path / "guest"
    for folder in (workspace, record, home / ".local" / "bin", home / ".claude"):
        folder.mkdir(parents=True)
    (workspace / "TASK.md").write_text("Make the tests pass.")
    fake = home / ".local" / "bin" / "claude"
    fake.write_text(_FAKE_CLAUDE)
    fake.chmod(0o755)
    return {
        "PATH": os.environ["PATH"],
        ENV_HARNESS_DIR: str(tmp_path / "harness"),
        "ASCENT_TASK": str(workspace / "TASK.md"),
        "RECORD": str(record),
    }, home


def _run(script: str, tmp_path: Path, env: dict[str, str], home: Path) -> subprocess.CompletedProcess[str]:
    """Run a harness script with the fixed guest home moved to the stand-in login folder.

    Args:
        script: The shell script that names the guest home.
        tmp_path: Pytest's temporary folder.
        env: The step env.
        home: The stand-in guest home.

    Returns:
        The finished process.
    """
    return subprocess.run(
        ["bash", "-c", script.replace(GUEST_HOME, str(home))],
        cwd=tmp_path / "repo",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_claude_code_is_registered_for_the_harness_step() -> None:
    """Register the harness, and read its launch file from the harness folder (SKY-1090)."""
    assert REGISTRY[BLACKBOX_HARNESS_CLAUDE_CODE] is SPEC
    assert reads_harness_dir(SPEC)
    assert SPEC.supported_efforts == ()


def test_guest_home_matches_the_login_folder_mount() -> None:
    """Keep the harness copy of the guest home equal to the folder that the login-folder copy mounts on."""
    assert GUEST_HOME == cli_login_folders.GUEST_HOME


def test_launch_holds_no_gateway_key_and_no_token() -> None:
    """Give Claude Code its sign-in only from the login folder: no gateway key or URL, and no token env."""
    launch = SPEC.launch("sonnet", _GATEWAY)

    assert not {"ASCENT_MODEL_KEY", "ASCENT_MODEL_URL", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"} & set(
        launch.env
    )
    assert "secret-key" not in repr(launch)
    assert "gw.example" not in repr(launch)
    assert json.loads(launch.files[MCP_CONFIG_FILE]) == {"mcpServers": {}}


def test_entry_script_has_no_gateway_key() -> None:
    """Keep the gateway key out of the step script, which the step log keeps, and give no file a key slot."""
    assert "secret-key" not in harness_entry(SPEC, "sonnet", _GATEWAY, None, "claude")
    assert all("@@ASCENT_MODEL_KEY@@" not in text for text in SPEC.launch("sonnet", _GATEWAY).files.values())


@pytest.mark.parametrize("guarded", [False, True], ids=["open", "guarded"])
def test_run_reads_the_login_folder_and_skips_repository_settings(tmp_path: Path, guarded: bool) -> None:
    """Run ``claude -p`` from the login folder with user settings only, no MCP server and the task text.

    With the guard set, Claude Code loads the refusal hook file as extra settings.

    Args:
        tmp_path: Pytest's temporary folder.
        guarded: Whether the step sets ``APP_GUARD_CODEX``.
    """
    env, home = _box(tmp_path)
    if guarded:
        env["APP_GUARD_CODEX"] = str(tmp_path / "guard-hooks.json")
    launch = SPEC.launch("sonnet", _GATEWAY)
    for name, text in launch.files.items():
        (tmp_path / "harness" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "harness" / name).write_text(text)
    record = tmp_path / "record"

    result = _run(f"{launch.install_command} && {launch.run_command}", tmp_path, env, home)

    assert result.returncode == 0, result.stderr
    assert launch.parse_output(result.stdout)[0] == "done"
    assert (record / "home").read_text().strip() == str(home)
    args = (record / "args").read_text().splitlines()
    assert args[0] == "-p"
    assert args[-2:] == ["--", "Make the tests pass."]
    assert "--model" not in args
    assert args[args.index("--setting-sources") + 1] == "user"
    assert args[args.index("--mcp-config") + 1] == str(tmp_path / "harness" / MCP_CONFIG_FILE)
    assert {"--strict-mcp-config", "--dangerously-skip-permissions"} <= set(args)
    assert ("--settings" in args) is guarded
    if guarded:
        assert args[args.index("--settings") + 1] == env["APP_GUARD_CODEX"]
    assert (record / "secret_names").read_text().split() == []
    assert sorted(path.name for path in (tmp_path / "repo").iterdir()) == ["TASK.md"]


def test_entry_stops_with_a_clear_message_when_no_login_folder_is_mounted(tmp_path: Path) -> None:
    """Stop before the run when the sandbox has no ``claude`` binary from the login folder.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    env, home = _box(tmp_path)
    (home / ".local" / "bin" / "claude").unlink()

    result = _run(harness_entry(SPEC, "sonnet", _GATEWAY, None), tmp_path, env, home)

    assert result.returncode != 0
    assert "Sign in to Claude in the Mac app" in result.stderr
    assert not (tmp_path / "record" / "args").exists()


def test_routed_model_id_stays_out_of_the_run_command(tmp_path: Path) -> None:
    """Keep the run's routed model id out of ``claude``'s arguments, so a plan CLI uses its own model.

    A model id with shell characters also runs no command.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    env, home = _box(tmp_path)
    launch = SPEC.launch("anthropic/claude-sonnet-4.5; touch pwned", _GATEWAY)
    (tmp_path / "harness" / ".app" / "claude").mkdir(parents=True)

    _run(launch.run_command, tmp_path, env, home)

    args = (tmp_path / "record" / "args").read_text().splitlines()
    assert "--model" not in args
    assert not any("claude-sonnet-4.5" in arg for arg in args)
    assert not (tmp_path / "repo" / "pwned").exists()


def test_an_effort_level_is_refused() -> None:
    """Refuse any effort level: the harness declares none."""
    with pytest.raises(ServiceError, match=r"^claude_code does not take an effort level"):
        SPEC.launch("sonnet", _GATEWAY, reasoning_effort="high")


def test_proposer_mcp_servers_are_refused() -> None:
    """Refuse [proposer] MCP servers: their relay is a gateway path, and this harness has no gateway."""
    with pytest.raises(ServiceError, match="cannot load \\[proposer\\] mcp servers"):
        SPEC.launch("sonnet", _GATEWAY, mcp_servers=("docs",))


@pytest.mark.parametrize(
    "name",
    [
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
    ],
)
def test_run_removes_env_that_overrides_the_login_folder_token(tmp_path: Path, name: str) -> None:
    """Remove each env name that Claude Code prefers over the login-folder token (SKY-1218).

    Args:
        tmp_path: Pytest's temporary folder.
        name: The env name that the sandbox env holds.
    """
    env, home = _box(tmp_path)
    env[name] = "fixture-not-a-secret"
    launch = SPEC.launch("sonnet", _GATEWAY)
    (tmp_path / "harness" / ".app" / "claude").mkdir(parents=True)

    result = _run(launch.run_command, tmp_path, env, home)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "record" / "secret_names").read_text().split() == []


def test_run_keeps_the_login_folder_token(tmp_path: Path) -> None:
    """Keep ``CLAUDE_CODE_OAUTH_TOKEN``: the login-folder copy gives the box its sign-in only this way (SKY-1215).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    env, home = _box(tmp_path)
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "fixture-not-a-token"
    launch = SPEC.launch("sonnet", _GATEWAY)
    (tmp_path / "harness" / ".app" / "claude").mkdir(parents=True)

    result = _run(launch.run_command, tmp_path, env, home)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "record" / "secret_names").read_text().split() == ["CLAUDE_CODE_OAUTH_TOKEN"]


def test_effort_check_says_the_harness_takes_no_effort_level() -> None:
    """Say that Claude Code takes no effort level, not an empty list of levels."""
    # ``model_construct`` skips the local-mode check, which this test does not cover.
    proposer = BlackboxProposer.model_construct(harness=BLACKBOX_HARNESS_CLAUDE_CODE, host_cli=None)

    with pytest.raises(ServiceError) as raised:
        _check_proposer_effort(proposer, "high")

    assert str(raised.value) == (
        "The claude_code proposer does not support the 'high' effort level. It takes no effort level."
    )


def test_a_proposer_box_from_the_broker_gives_claude_the_login_folder_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Carry the login copy's token from ``run_copy`` through the broker's box env to ``claude`` (SKY-1215, SKY-1218).

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's patch fixture.
    """
    token = "fixture-login-token"

    @contextlib.asynccontextmanager
    async def fake_copy(cli: str, settings: Settings, *, lifetime_seconds: float = 0.0) -> AsyncGenerator[RunLogin]:
        """Yield a login like the real Claude copy: a mount and the token env.

        Args:
            cli: The vendor CLI.
            settings: Unused.
            lifetime_seconds: Unused.

        Yields:
            The login of the copy.
        """
        yield RunLogin(HostMount("/copies/claude", GUEST_HOME), {"CLAUDE_CODE_OAUTH_TOKEN": token})

    monkeypatch.setattr(sandbox_broker, "run_copy", fake_copy)
    runtime = FakeRuntime()
    broker = SandboxBroker(runtime, image=IMAGE, max_lifetime_seconds=120)
    broker.allow_login("claude", Settings())
    broker.handle("open", {"request_id": "proposer", "spec": {"lifetime_seconds": 60, "login": True}})
    broker.close()
    # The box's own HOME and PATH name guest folders; the stand-in run keeps the host's.
    box_env = {name: value for name, value in runtime.specs[0].env.items() if name not in {"HOME", "PATH"}}
    env, home = _box(tmp_path)
    env.update(box_env, EXPECTED_LOGIN=token)
    launch = SPEC.launch("sonnet", _GATEWAY)
    (tmp_path / "harness" / ".app" / "claude").mkdir(parents=True)

    result = _run(launch.run_command, tmp_path, env, home)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "record" / "login_matches").exists()
    assert (tmp_path / "record" / "secret_names").read_text().split() == ["CLAUDE_CODE_OAUTH_TOKEN"]
