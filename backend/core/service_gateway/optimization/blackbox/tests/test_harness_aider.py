"""Tests for the Aider harness: registry entry, launch, protected build and output parsing."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from core.models.blackbox import BLACKBOX_HARNESS_AIDER, BlackboxProposer

from ..harness import harness_entry
from ..harnesses import REGISTRY
from ..harnesses.aider import (
    _SNAPSHOT_UNTRACKED_WORKSPACE,
    AIDER_CONFIG_FILE,
    AIDER_VERSION,
    SPEC,
)
from ..harnesses.base import GatewayConfig
from ..service import _check_proposer_effort

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


def test_registry_lists_aider_with_its_pin_and_plain_parser() -> None:
    """Aider registers under its own id with a pinned release and the plain parser."""
    assert REGISTRY["aider"] is SPEC
    assert SPEC.binary == "aider"
    assert SPEC.version == AIDER_VERSION == "0.86.2"
    assert SPEC.output_format == "plain"
    assert SPEC.supported_efforts is None


def test_config_lives_in_the_harness_folder_and_routes_to_the_gateway() -> None:
    """Write the config under the harness folder with the gateway URL, and keep the key in the environment."""
    launch = SPEC.launch("m", _GATEWAY)

    assert list(launch.files) == [AIDER_CONFIG_FILE] == ["aider/aider.conf.yml"]
    config = launch.files[AIDER_CONFIG_FILE]
    assert f'openai-api-base: "{_GATEWAY.url}"' in config.splitlines()
    assert "secret-key" not in config
    assert "secret-key" not in launch.run_command
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"
    assert (
        'OPENAI_API_KEY="$ASCENT_MODEL_KEY" aider --config "$APP_HARNESS_DIR/aider/aider.conf.yml" '
        '--model "openai/$ASCENT_MODEL" --message-file "$ASCENT_TASK"'
    ) in launch.run_command
    assert launch.install_command is not None
    assert f"aider-chat=={AIDER_VERSION}" in launch.install_command


@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
def test_every_effort_reaches_the_config_unchanged(effort: str) -> None:
    """With no declared levels, submit accepts every effort and the config sends it as given.

    Args:
        effort: A Skynet effort level.
    """
    _check_proposer_effort(BlackboxProposer(harness=BLACKBOX_HARNESS_AIDER), effort)

    lines = SPEC.launch("m", _GATEWAY, reasoning_effort=effort).files[AIDER_CONFIG_FILE].splitlines()

    assert f'reasoning-effort: "{effort}"' in lines
    assert "check-model-accepts-settings: false" in lines


def test_no_effort_keeps_the_aider_default() -> None:
    """No effort writes no effort setting."""
    assert "reasoning-effort" not in SPEC.launch("m", _GATEWAY).files[AIDER_CONFIG_FILE]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_snapshot_commits_a_plain_workspace_once(tmp_path: Path) -> None:
    """A workspace that is not a git repo is committed so Aider can see its files; a repo is left alone."""
    (tmp_path / "task.txt").write_text("files before the run\n")
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}

    for _ in range(2):
        subprocess.run(["sh", "-c", _SNAPSHOT_UNTRACKED_WORKSPACE + "true"], cwd=tmp_path, env=env, check=True)

    log = subprocess.run(
        ["git", "log", "--format=%an <%ae> %s"], cwd=tmp_path, env=env, check=True, capture_output=True, text=True
    )
    assert log.stdout.splitlines() == ["Agent <agent@localhost> Task files before agent run"]
    tracked = subprocess.run(["git", "ls-files"], cwd=tmp_path, env=env, check=True, capture_output=True, text=True)
    assert tracked.stdout.split() == ["task.txt"]


def test_harness_entry_installs_then_writes_the_files_in_the_harness_folder() -> None:
    """The proposer entry installs aider, writes its files under the harness folder, runs it, and holds no key."""
    spec = SPEC
    launch = spec.launch("m", _GATEWAY)

    script = harness_entry(spec, "m", _GATEWAY, None)

    assert "secret-key" not in script
    assert launch.install_command is not None
    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert "python3 -I -c " in script
    assert all(f'"{name}"' in script for name in launch.files)
    assert script.rstrip("\n").endswith(launch.run_command)
