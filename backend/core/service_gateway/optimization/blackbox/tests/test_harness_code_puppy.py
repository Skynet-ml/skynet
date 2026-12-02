"""Tests for the Code Puppy harness: registry entry, gateway-only launch, protected env and output parsing."""

from __future__ import annotations

import json

import pytest

from core.exceptions import ServiceError

from ..harness import harness_entry, reads_harness_dir
from ..harnesses.base import GatewayConfig
from ..harnesses.code_puppy import CODE_PUPPY_EFFORTS, CODE_PUPPY_MCP_FILES, CODE_PUPPY_MODELS_FILE, SPEC

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


def test_spec_declares_the_levels_the_launch_accepts() -> None:
    """Submit and the launch check one constant, so both refuse the same levels."""
    assert SPEC.supported_efforts == CODE_PUPPY_EFFORTS == ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def test_launch_files_live_in_the_harness_folder_and_hold_no_key() -> None:
    """Write the model and MCP files under the harness folder, and copy them from it into the run's XDG folders."""
    launch = SPEC.launch("m", _GATEWAY, mcp_servers=("docs",))

    assert list(launch.files) == [CODE_PUPPY_MODELS_FILE, *CODE_PUPPY_MCP_FILES]
    assert all(path.startswith("code_puppy/") for path in launch.files)
    endpoint = json.loads(launch.files[CODE_PUPPY_MODELS_FILE])["app"]["custom_endpoint"]
    assert endpoint == {"url": _GATEWAY.url, "api_key": "$CODE_PUPPY_API_KEY"}
    assert '"$APP_HARNESS_DIR/code_puppy/extra_models.json" > "$XDG_DATA_HOME/code_puppy/extra_models.json"' in (
        launch.run_command
    )
    for path, name in CODE_PUPPY_MCP_FILES.items():
        assert f'cp "$APP_HARNESS_DIR/{path}" "$XDG_CONFIG_HOME/code_puppy/{name}"' in launch.run_command
    assert all("secret-key" not in text for text in launch.files.values())
    assert "secret-key" not in launch.run_command
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"


@pytest.mark.parametrize("effort", CODE_PUPPY_EFFORTS)
def test_supported_level_reaches_the_config_and_the_model_entry(effort: str) -> None:
    """Pass each declared level to ``puppy.cfg`` and advertise it on the model entry, so Code Puppy sends it.

    Args:
        effort: A declared level.
    """
    launch = SPEC.launch("m", _GATEWAY, reasoning_effort=effort)

    assert f"model_settings_app_reasoning_effort = {effort}" in launch.run_command
    entry = json.loads(launch.files[CODE_PUPPY_MODELS_FILE])["app"]
    assert entry["setting_choices"] == {"reasoning_effort": [effort]}


def test_launch_refuses_an_unknown_level() -> None:
    """Refuse in the launch a level that Code Puppy does not know."""
    with pytest.raises(ServiceError, match="Code Puppy harness does not support the effort 'High'"):
        SPEC.launch("m", _GATEWAY, reasoning_effort="High")


def test_launch_reads_the_harness_folder_so_the_step_accepts_it() -> None:
    """The Code Puppy launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept it (SKY-1090)."""
    assert reads_harness_dir(SPEC)


def test_harness_entry_installs_then_writes_the_files_in_the_harness_folder() -> None:
    """The proposer entry installs Code Puppy, writes its files under the harness folder, runs it, and holds no key."""
    spec = SPEC
    launch = spec.launch("m", _GATEWAY)

    script = harness_entry(spec, "m", _GATEWAY, None)

    assert "secret-key" not in script
    assert launch.install_command is not None
    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert "python3 -I -c " in script
    assert all(f'"{name}"' in script for name in launch.files)
    assert script.rstrip("\n").endswith(launch.run_command)
