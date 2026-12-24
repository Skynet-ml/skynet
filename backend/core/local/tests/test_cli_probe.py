"""Tests for the Docker probe, the probe environment and the agy sign-in check."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.config import Settings
from core.local.claude_code import claude_env
from core.local.cli_probe import antigravity_signed_out, cli_env, docker_status
from core.local.codex_cli import codex_env
from core.local.terminal import shell_env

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
