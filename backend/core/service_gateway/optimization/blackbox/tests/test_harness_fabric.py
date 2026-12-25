"""Tests for the NeMo Fabric harness: registry entry, pinned install, gateway-only config, protected env and parsing."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESS_FABRIC

from ..harness import GatewayConfig, _with_relay_config, build_launch, harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.fabric import FABRIC_CONFIG_FILE, SPEC

# Stand-in for uv: ``--version`` answers as the pinned release does, ``venv``
# makes a real stdlib venv, and ``pip install`` copies the fake Fabric package
# into it and logs the requested pins. No network.
_FAKE_UV = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "uv 0.13.11 (0123abcd 2026-01-01)"; exit 0; fi
printf '%s\\n' "$*" >> "$FAKE_UV_LOG"
if [ "$1" = "venv" ]; then exec "$REAL_PYTHON" -m venv --without-pip "$4"; fi
if [ "$1" = "pip" ]; then
  exec "$4" -c \\
    'import shutil, sys, sysconfig; '\\
'shutil.copytree(sys.argv[1], sysconfig.get_paths()["purelib"], dirs_exist_ok=True)' \\
    "$FAKE_PACKAGE"
fi
exit 2
"""


def test_spec_declares_the_six_codex_efforts_for_the_submit_check() -> None:
    """Declare exactly the Codex efforts on the spec, so submit refuses any other effort before paid work."""
    assert REGISTRY[BLACKBOX_HARNESS_FABRIC].supported_efforts == ("none", "minimal", "low", "medium", "high", "xhigh")


_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="gw-parent-key")
_BOX_URL = "http://127.0.0.1:9/v1"


def _write_step_files(tmp_path: Path, effort: str | None) -> dict:
    """Run the proposer step's file writer for one Fabric launch with a fake box URL, and read the config.

    Args:
        tmp_path: The folder that stands in for ``$APP_HARNESS_DIR``.
        effort: The run's reasoning effort.

    Returns:
        The written Fabric config.
    """
    launch = build_launch(SPEC, "m", _GATEWAY, effort)
    env = {"PATH": os.environ["PATH"], "APP_HARNESS_DIR": str(tmp_path), "ASCENT_MODEL_URL": _BOX_URL}
    subprocess.run(["sh", "-c", _with_relay_config("true", launch.files, _GATEWAY)], env=env, check=True, timeout=30)
    return json.loads((tmp_path / FABRIC_CONFIG_FILE).read_text(encoding="utf-8"))


def test_harness_entry_installs_fabric_and_reads_its_config_from_the_harness_folder(tmp_path: Path) -> None:
    """The step installs Fabric, writes its config under the harness folder with the box URL, and holds no key."""
    launch = build_launch(SPEC, "m", _GATEWAY, None)
    script = harness_entry(SPEC, "m", _GATEWAY, None)

    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert _GATEWAY.api_key not in script
    assert list(launch.files) == [FABRIC_CONFIG_FILE]
    assert launch.run_command.endswith(f'"$APP_HARNESS_DIR/{FABRIC_CONFIG_FILE}"')

    config = _write_step_files(tmp_path, None)
    assert config["models"]["default"]["base_url"] == _BOX_URL
    assert "reasoning_effort" not in config["harness"]["settings"]


@pytest.mark.parametrize("effort", SPEC.supported_efforts or ())
def test_harness_entry_passes_each_declared_effort_to_fabric(tmp_path: Path, effort: str) -> None:
    """Each declared Codex effort reaches the written Fabric config unchanged.

    Args:
        tmp_path: The stand-in harness folder.
        effort: A declared Codex effort.
    """
    harness_entry(SPEC, "m", _GATEWAY, effort)

    assert _write_step_files(tmp_path, effort)["harness"]["settings"]["reasoning_effort"] == effort


def test_harness_entry_refuses_an_effort_fabric_does_not_declare() -> None:
    """``max`` is not a Codex effort, so the step build stops before a run with another effort."""
    with pytest.raises(ServiceError, match="max"):
        harness_entry(SPEC, "m", _GATEWAY, "max")


def test_fabric_launch_reads_the_harness_folder_and_keeps_the_key_out_of_its_files() -> None:
    """Staging and the step accept Fabric: its run reads ``$APP_HARNESS_DIR`` and no launch file holds the key."""
    launch = build_launch(SPEC, "m", _GATEWAY, None)

    assert reads_harness_dir(SPEC)
    assert all(_GATEWAY.api_key not in text for text in launch.files.values())


def test_fabric_gives_codex_no_hidden_retries_to_the_metered_gateway() -> None:
    """Keep the Codex request and stream retries at 0 under Fabric, as in the Codex harness (SKY-1170)."""
    config = json.loads(SPEC.launch("m", _GATEWAY).files[FABRIC_CONFIG_FILE])
    overrides = config["harness"]["settings"]["config_overrides"]

    assert overrides["model_providers.app.request_max_retries"] == 0
    assert overrides["model_providers.app.stream_max_retries"] == 0
