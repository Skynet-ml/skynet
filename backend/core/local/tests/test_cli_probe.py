"""Tests for the Docker probe, the probe environment and the agy sign-in check."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.config import Settings
from core.local import cli_probe
from core.local.claude_code import claude_env
from core.local.cli_probe import antigravity_signed_out, cli_env, docker_status
from core.local.codex_cli import codex_env
from core.local.terminal import shell_env
from core.platform_compat import IS_WINDOWS

# Every name from the review rounds, written out, plus unrelated backend
# variables and NODE_OPTIONS: none may reach a probe command.
DROPPED_LITERALS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "FACTORY_API_KEY",
    "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN",
    "ANTHROPIC_BASE_URL",
    "AWS_BEARER_TOKEN_BEDROCK",
    "OPENAI_BASE_URL",
    "FACTORY_API_BASE_URL",
    "FACTORY_API_BASE_URL_EU",
    "FACTORY_HOME_OVERRIDE",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_GATEWAY",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_CONFIG_DIR",
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_UNIX_SOCKET",
    "OPENAI_FEDERATION_RULE_ID",
    "OPENAI_IDENTITY_TOKEN_FILE",
    "NODE_OPTIONS",
    "DATABASE_URL",
    "APP_SECRET_KEY",
    "OPENROUTER_API_KEY",
    "SKYNET_RANDOM_JUNK_7F3A",
    "FACTORY_EXTRA_CA_CERTS",
    # A host Claude Code token must never leave the backend (SKY-1218).
    "CLAUDE_CODE_OAUTH_TOKEN",
    # Only the Docker probe runs now, so the CLI homes stay out (SKY-1219). A chat's own
    # CLI gets its folder from ``cli_folder_env``.
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "CODEX_CA_CERTIFICATE",
)
# The allow-list, written out, so a change to it fails here.
KEPT_LITERALS = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "LANG",
    "TERM",
    "TZ",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "LC_ALL",
    "LC_CTYPE",
    "XDG_CONFIG_HOME",
)


def _settings(tmp_path: Path, **overrides: str) -> Settings:
    """Build settings with no Docker CLI.

    Args:
        tmp_path: Directory for the missing Docker binary path.
        **overrides: ``docker_bin`` or other overrides.

    Returns:
        Settings with the overrides applied.
    """
    update = {"docker_bin": str(tmp_path / "missing-binary"), **overrides}
    return Settings(_env_file=None).model_copy(update=update)  # type: ignore[call-arg]


def test_cli_env_is_exactly_the_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep only the allow-listed variables, from a parent that also has every dropped name.

    Args:
        monkeypatch: Pytest fixture used to set the variables.
    """
    for key in list(os.environ):
        monkeypatch.delenv(key)
    for key in KEPT_LITERALS:
        monkeypatch.setenv(key, f"kept-{key}")
    for key in DROPPED_LITERALS:
        monkeypatch.setenv(key, "fixture-not-a-key")
    env = cli_env()
    assert set(env) == set(KEPT_LITERALS)
    assert env["HOME"] == "kept-HOME"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


# The usual Windows spelling, written out, so a change to the Windows list fails here.
_WINDOWS_LITERALS = (
    "SystemRoot",
    "windir",
    "ComSpec",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "ProgramData",
)


@pytest.mark.parametrize("windows", [True, False])
def test_cli_env_keeps_the_windows_system_names_only_on_windows(monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
    """Keep the names a Windows program needs, in any case, and drop every secret and Docker name.

    Args:
        monkeypatch: Pytest fixture used to set the variables.
        windows: Whether the host is Windows.
    """
    dropped = dict.fromkeys((*DROPPED_LITERALS, "Anthropic_Api_Key", "DOCKER_HOST"), "fixture-not-a-key")
    kept = dict.fromkeys(("Path", *_WINDOWS_LITERALS), "kept")
    monkeypatch.setattr(cli_probe, "IS_WINDOWS", windows)
    # A plain dict, because the Mac's own environment tells the case of a name apart.
    monkeypatch.setattr(cli_probe.os, "environ", {**kept, **dropped})
    assert cli_env() == (kept if windows else {})


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
def test_a_program_starts_with_cli_env_on_real_windows() -> None:
    """Run a batch command and find the temporary folder with only the allowed variables."""
    command = [os.environ["COMSPEC"], "/d", "/c", "echo %TEMP%"]
    result = subprocess.run(command, env=cli_env(), capture_output=True, text=True, timeout=30, check=True)
    assert result.stdout.strip() == os.environ["TEMP"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Error: Authentication required", True),
        ("Please sign in to continue", True),
        ("Gemini Models\tFive Hour Limit Remaining\t98%", False),
    ],
)
def test_antigravity_signed_out_reads_the_sign_in_errors(text: str, expected: bool) -> None:
    """Tell a signed-out agy answer from a normal one.

    Args:
        text: agy's output.
        expected: Whether it says no account is signed in.
    """
    assert antigravity_signed_out(text) is expected


def test_docker_status(tmp_path: Path) -> None:
    """Docker is available only when ``docker info`` succeeds."""
    assert docker_status(_settings(tmp_path))[0] is False

    ok = tmp_path / "docker-ok"
    ok.write_text("#!/bin/sh\necho 28.0.1\n", encoding="utf-8")
    ok.chmod(0o755)
    assert docker_status(_settings(tmp_path, docker_bin=str(ok))) == (True, None)

    down = tmp_path / "docker-down"
    down.write_text("#!/bin/sh\necho 'Cannot connect to the Docker daemon' >&2\nexit 1\n", encoding="utf-8")
    down.chmod(0o755)
    assert docker_status(_settings(tmp_path, docker_bin=str(down))) == (False, "Cannot connect to the Docker daemon")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ((0, "linux\n"), (True, None)),
        ((0, "windows\n"), (False, cli_probe.DOCKER_WINDOWS_CONTAINERS)),
        ((0, "\n"), (False, cli_probe.DOCKER_NOT_RUNNING)),
        ((1, ""), (False, cli_probe.DOCKER_NOT_RUNNING)),
        (None, (False, cli_probe.DOCKER_NOT_RUNNING)),
    ],
)
def test_docker_status_on_windows_names_the_step(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answer: tuple[int, str] | None,
    expected: tuple[bool, str | None],
) -> None:
    """Tell apart no engine, Windows containers and ready, and give the CLI its folders but no key.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder for the settings.
        answer: The exit code and output of ``docker info``; ``None`` is a timeout.
        expected: The status.
    """
    seen: list[tuple[list[str], dict[str, str]]] = []

    def run(args: list[str], *, env: dict[str, str], **_: Any) -> subprocess.CompletedProcess[str]:
        """Answer ``docker info``."""
        seen.append((args, env))
        if answer is None:
            raise subprocess.TimeoutExpired(args, 15)
        return subprocess.CompletedProcess(args, answer[0], stdout=answer[1], stderr="error")

    monkeypatch.setattr(cli_probe, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_probe.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli_probe.subprocess, "run", run)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop-linux")
    monkeypatch.setenv("OPENAI_API_KEY", "secret")

    assert docker_status(_settings(tmp_path, docker_bin="docker")) == expected
    ((args, env),) = seen
    assert args == ["docker", "info", "--format", "{{.OSType}}"]
    assert env["DOCKER_CONTEXT"] == "desktop-linux"
    assert r"C:\Windows" in env.values()
    assert "OPENAI_API_KEY" not in env


def test_docker_status_on_windows_without_docker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Say to install an engine when there is no Docker program.

    Args:
        monkeypatch: Pytest patch helper.
        tmp_path: The folder with no Docker program.
    """
    monkeypatch.setattr(cli_probe, "IS_WINDOWS", True)
    assert docker_status(_settings(tmp_path)) == (False, cli_probe.DOCKER_NOT_INSTALLED)


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("@echo linux", (True, None)),
        ("@echo windows", (False, cli_probe.DOCKER_WINDOWS_CONTAINERS)),
        ("@exit /b 1", (False, cli_probe.DOCKER_NOT_RUNNING)),
        (None, (False, cli_probe.DOCKER_NOT_INSTALLED)),
    ],
)
def test_docker_status_on_real_windows(tmp_path: Path, script: str | None, expected: tuple[bool, str | None]) -> None:
    """Start a fake Docker program on Windows and read each state.

    Args:
        tmp_path: The folder for the fake.
        script: The fake's batch code; ``None`` makes no fake.
        expected: The status.
    """
    fake = tmp_path / "docker.cmd"
    if script is not None:
        fake.write_text(script + "\r\n", encoding="utf-8")
    assert docker_status(_settings(tmp_path, docker_bin=str(fake))) == expected


def test_each_cli_gets_only_its_own_folder_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat turn uses the folder that the token counts read, and no other CLI gets that variable.

    Args:
        monkeypatch: Pytest patch helper.
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/work/claude")
    monkeypatch.setenv("CODEX_HOME", "/work/codex")

    assert claude_env()["CLAUDE_CONFIG_DIR"] == "/work/claude"
    assert "CODEX_HOME" not in claude_env()
    assert codex_env()["CODEX_HOME"] == "/work/codex"
    assert "CLAUDE_CONFIG_DIR" not in codex_env()
    shell = shell_env()
    assert (shell["CLAUDE_CONFIG_DIR"], shell["CODEX_HOME"]) == ("/work/claude", "/work/codex")

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
    assert "CLAUDE_CONFIG_DIR" not in claude_env()
