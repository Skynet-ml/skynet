"""Tests for the Apple container runtime probe and the local status it feeds (SKY-877).

A fake ``container`` script replaces the real CLI, which this machine may not
have. It logs each call and fails the calls that a marker file names.
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.routers.local_runtime import create_local_runtime_router
from core.api.tests.conftest import bypass_auth
from core.config import Settings
from core.config import settings as global_settings
from core.i18n import t

from .. import container_sandbox
from ..container_sandbox import CONTAINER_UNAVAILABLE, container_sandbox_unavailable_reason, container_status

IMAGE = "skynet-local-sandbox:0.4.1"
STATE_ENV = "SKYNET_FAKE_CONTAINER_STATE"

FAKE_CONTAINER = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path

    state = Path(os.environ["SKYNET_FAKE_CONTAINER_STATE"])
    args = sys.argv[1:]
    with (state / "calls.jsonl").open("a") as log:
        log.write(json.dumps(args) + "\\n")
    if args[:2] == ["system", "status"] and (state / "status_fail").exists():
        sys.exit(1)
    if args[:2] == ["image", "inspect"] and (state / "image_missing").exists():
        sys.exit(1)
    """
)


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake ``container`` CLI on an Apple silicon host and clear the probe cache.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Sets the fake's state directory and the host platform.

    Returns:
        The fake CLI path. Its state directory is ``tmp_path``.
    """
    binary = tmp_path / "container"
    binary.write_text(f"#!{sys.executable}\n{FAKE_CONTAINER}")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv(STATE_ENV, str(tmp_path))
    monkeypatch.setattr(container_sandbox.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(container_sandbox.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(container_sandbox, "_probe_cache", {})
    return binary


def _settings(*, container_bin: str = "container", local_sandbox_image: str = IMAGE) -> Settings:
    """Build local Apple container settings without the developer's ``.env`` file.

    Args:
        container_bin: The ``container`` CLI path.
        local_sandbox_image: The local job image.

    Returns:
        A fresh ``Settings`` instance.
    """
    return Settings(
        _env_file=None,
        local_mode=True,
        api_host="127.0.0.1",
        local_sandbox_provider="apple_container",
        local_sandbox_image=local_sandbox_image,
        container_bin=container_bin,
    )


def _calls(state: Path) -> list[list[str]]:
    """Read every call that the fake CLI logged.

    Args:
        state: The fake's state directory.

    Returns:
        The argument lists, in call order.
    """
    log = state / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_running_runtime_with_the_image_is_ready(fake_cli: Path) -> None:
    """Report no reason when the service runs and the image is loaded."""
    assert container_sandbox_unavailable_reason(_settings(container_bin=str(fake_cli))) is None
    assert _calls(fake_cli.parent) == [["system", "status"], ["image", "inspect", IMAGE]]


def test_a_missing_cli_is_unavailable(fake_cli: Path) -> None:
    """Report the runtime unavailable when the CLI path names no program."""
    settings = _settings(container_bin=str(fake_cli.parent / "missing"))
    assert container_sandbox_unavailable_reason(settings) == CONTAINER_UNAVAILABLE


def test_a_stopped_service_is_unavailable(fake_cli: Path) -> None:
    """Report the runtime unavailable when ``container system status`` fails."""
    (fake_cli.parent / "status_fail").touch()
    assert container_sandbox_unavailable_reason(_settings(container_bin=str(fake_cli))) == CONTAINER_UNAVAILABLE


@pytest.mark.parametrize("image", ["", IMAGE])
def test_a_missing_image_is_reported(fake_cli: Path, image: str) -> None:
    """Report the missing image when no image is set or the runtime does not have it."""
    (fake_cli.parent / "image_missing").touch()
    settings = _settings(container_bin=str(fake_cli), local_sandbox_image=image)
    assert container_sandbox_unavailable_reason(settings) == t("sandbox.docker_image_missing")


@pytest.mark.parametrize(("system", "machine"), [("Darwin", "x86_64"), ("Linux", "arm64")])
def test_other_hosts_are_unavailable(
    fake_cli: Path, monkeypatch: pytest.MonkeyPatch, system: str, machine: str
) -> None:
    """Report the runtime unavailable off an Apple silicon Mac, with no CLI call."""
    monkeypatch.setattr(container_sandbox.platform, "system", lambda: system)
    monkeypatch.setattr(container_sandbox.platform, "machine", lambda: machine)
    assert container_sandbox_unavailable_reason(_settings(container_bin=str(fake_cli))) == CONTAINER_UNAVAILABLE
    assert _calls(fake_cli.parent) == []


def test_the_answer_is_reused_for_a_few_seconds(fake_cli: Path) -> None:
    """Probe once for two questions about the same CLI and image."""
    settings = _settings(container_bin=str(fake_cli))
    assert container_sandbox_unavailable_reason(settings) is None
    assert container_sandbox_unavailable_reason(settings) is None
    assert len(_calls(fake_cli.parent)) == 2


def test_container_status_pairs_the_flag_and_the_reason(fake_cli: Path) -> None:
    """Return the status-route pair for a ready and a stopped runtime."""
    assert container_status(_settings(container_bin=str(fake_cli))) == (True, None)
    (fake_cli.parent / "status_fail").touch()
    assert container_status(_settings(container_bin=str(fake_cli), local_sandbox_image="")) == (
        False,
        CONTAINER_UNAVAILABLE,
    )


@pytest.fixture
def status_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a client for the local status route in local mode, with no real CLIs.

    Args:
        monkeypatch: Turns on local mode and points every CLI at a missing path.

    Returns:
        A ``TestClient`` over the local runtime router.
    """
    monkeypatch.setattr(global_settings, "local_mode", True)
    for name in ("codex_bin", "claude_bin", "docker_bin"):
        monkeypatch.setattr(global_settings, name, "/nonexistent/skynet-test-binary")
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    return TestClient(app)


def test_status_reports_the_container_runtime_for_apple_container(
    status_client: TestClient, fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report the container runtime, not Docker, when the Mac app picks Apple container."""
    monkeypatch.setattr(global_settings, "local_sandbox_provider", "apple_container")
    monkeypatch.setattr(global_settings, "container_bin", str(fake_cli))
    monkeypatch.setattr(global_settings, "local_sandbox_image", IMAGE)
    body = status_client.get("/local/status").json()
    assert body["sandbox_provider"] == "apple_container"
    assert body["container"] == {"available": True, "error": None}
    assert "docker" not in body
    assert body["sandbox_image"] == IMAGE


def test_status_keeps_docker_for_the_docker_provider(
    status_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report Docker as before when the provider is Docker."""
    monkeypatch.setattr(global_settings, "local_sandbox_provider", "docker")
    body = status_client.get("/local/status").json()
    assert body["sandbox_provider"] == "docker"
    assert body["docker"]["available"] is False
    assert "container" not in body
