"""Tests for the Docker probe, the probe environment and the CLI rate-limit file."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.config import Settings
from core.local import cli_probe
from core.local.cli_probe import antigravity_signed_out, cli_env, docker_status, read_cli_limits, write_cli_limit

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
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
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
    "CODEX_CA_CERTIFICATE",
    "LC_ALL",
    "LC_CTYPE",
    "XDG_CONFIG_HOME",
)


def _settings(tmp_path: Path, **overrides: str) -> Settings:
    """Build settings with a state directory in ``tmp_path`` and no Docker CLI.

    Args:
        tmp_path: Directory used as the local state directory.
        **overrides: ``docker_bin`` or other overrides.

    Returns:
        Settings with the overrides applied.
    """
    update = {"docker_bin": str(tmp_path / "missing-binary"), "local_state_dir": str(tmp_path / "state"), **overrides}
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
    assert env["CLAUDE_CONFIG_DIR"] == "kept-CLAUDE_CONFIG_DIR"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_rate_limit_round_trips_and_expires(tmp_path: Path) -> None:
    """Read back each recorded limit with its reset time and message."""
    settings = _settings(tmp_path)
    future = datetime.now(UTC) + timedelta(hours=1)
    write_cli_limit(settings, "claude", future.replace(tzinfo=None), "usage limit reached")
    write_cli_limit(settings, "codex", datetime.now(UTC) - timedelta(minutes=1), "old limit")

    limits = read_cli_limits(settings)

    assert limits["claude"] == {"reset_at": future.isoformat(), "message": "usage limit reached"}
    assert limits["codex"]["message"] == "old limit"


def test_malformed_limits_file_reads_empty(tmp_path: Path) -> None:
    """A broken limits file reads as no limits."""
    settings = _settings(tmp_path)
    state = Path(settings.local_state_dir)
    state.mkdir()
    (state / cli_probe.CLI_LIMITS_FILENAME).write_text("not json", encoding="utf-8")
    assert read_cli_limits(settings) == {}

    (state / cli_probe.CLI_LIMITS_FILENAME).write_text(json.dumps({"claude": {"reset_at": 5}}), encoding="utf-8")
    assert read_cli_limits(settings) == {}


def test_write_cli_limit_needs_a_state_dir(tmp_path: Path) -> None:
    """Without a state directory there is nowhere to record a limit."""
    settings = _settings(tmp_path).model_copy(update={"local_state_dir": ""})

    with pytest.raises(ValueError, match="local_state_dir"):
        write_cli_limit(settings, "claude", datetime.now(UTC), "limit")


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
