"""Tests for a local CLI's sign-in and sign-out, which go only to its login folder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ...config import Settings
from .. import cli_login, cli_login_folders


def _settings(tmp_path: Path, provider: str) -> Settings:
    """Build local settings with a state folder in ``tmp_path``.

    Args:
        tmp_path: The local state folder.
        provider: The local sandbox provider.

    Returns:
        The settings.
    """
    return Settings(local_sandbox_provider=provider, local_state_dir=str(tmp_path))


def _install(tmp_path: Path, cli: str) -> None:
    """Put a small executable ``cli`` binary in its login folder.

    Args:
        tmp_path: The local state folder.
        cli: The vendor CLI.
    """
    path = tmp_path / "cli-logins" / cli / ".local" / "bin" / cli
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def no_helper_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if a sign-in or sign-out reaches a helper VM."""
    monkeypatch.setattr(cli_login_folders, "start_login", lambda *_a, **_k: pytest.fail("helper VM used"))
    monkeypatch.setattr(cli_login_folders, "sign_out", lambda *_a, **_k: pytest.fail("helper VM used"))


def test_apple_container_mode_signs_in_and_out_in_a_helper_vm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With Apple container VMs and the CLI in its login folder, sign-in and sign-out use the helper VM (SKY-1215)."""
    settings = _settings(tmp_path, "apple_container")
    for cli in ("claude", "codex"):
        _install(tmp_path, cli)
    calls: list[tuple[Any, ...]] = []
    started = {"status": "started", "url": "https://claude.ai/x", "user_code": None, "seconds_left": 600}
    monkeypatch.setattr(
        cli_login_folders, "start_login", lambda cli, _s, url_wait, **_k: calls.append(("in", cli, url_wait)) or started
    )
    monkeypatch.setattr(
        cli_login_folders, "sign_out", lambda cli, _s: calls.append(("out", cli)) or {"status": "signed_out"}
    )
    assert cli_login.start_cli_login("claude", settings, url_wait=3) == started
    assert cli_login.sign_out_cli("codex", settings) == {"status": "signed_out"}
    assert calls == [("in", "claude", 3), ("out", "codex")]


@pytest.mark.usefixtures("no_helper_vm")
@pytest.mark.parametrize("cli", ["claude", "codex", "antigravity"])
def test_docker_mode_sign_in_and_out_are_errors(tmp_path: Path, cli: Any) -> None:
    """Answer ``error`` on a provider with no login folder: no CLI runs on the host (SKY-1219).

    Args:
        tmp_path: The local state folder.
        cli: The vendor CLI.
    """
    settings = _settings(tmp_path, "docker")
    _install(tmp_path, cli)
    assert cli_login.start_cli_login(cli, settings) == {"status": "error", "url": None, "seconds_left": None}
    assert cli_login.sign_out_cli(cli, settings) == {"status": "error"}


@pytest.mark.usefixtures("no_helper_vm")
def test_apple_container_mode_without_the_cli_in_its_login_folder_is_an_error(tmp_path: Path) -> None:
    """Answer ``error`` until the setup step installs the CLI in its login folder (SKY-1219).

    Args:
        tmp_path: The local state folder.
    """
    settings = _settings(tmp_path, "apple_container")
    assert cli_login.start_cli_login("claude", settings) == {"status": "error", "url": None, "seconds_left": None}
    assert cli_login.sign_out_cli("claude", settings) == {"status": "error"}
