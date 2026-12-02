"""Tests for the OpenCode harness launch: harness-folder config, gateway-only model route and effort pass-through."""

from __future__ import annotations

import json

import pytest

from core.models.blackbox import BLACKBOX_HARNESS_OPENCODE, BlackboxProposer

from ..harness import harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.base import GatewayConfig
from ..harnesses.opencode import OPENCODE_CONFIG_FILE, OPENCODE_VERSION, SPEC
from ..service import _check_proposer_effort

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


def test_registry_lists_opencode_with_its_pin_and_parser() -> None:
    """OpenCode registers under its own id with a pinned release, the OpenCode parser and no effort limit."""
    assert REGISTRY[BLACKBOX_HARNESS_OPENCODE] is SPEC
    assert (SPEC.binary, SPEC.version, SPEC.output_format) == ("opencode", OPENCODE_VERSION, "opencode")
    assert SPEC.supported_efforts is None


def test_config_lives_in_the_harness_folder_and_the_run_names_it() -> None:
    """Write the config under the harness folder, not the repository root, and point ``OPENCODE_CONFIG`` at it."""
    launch = SPEC.launch("m", _GATEWAY)

    assert list(launch.files) == [OPENCODE_CONFIG_FILE] == ["opencode/opencode.json"]
    assert 'OPENCODE_CONFIG="$APP_HARNESS_DIR/opencode/opencode.json" ' in launch.run_command
    assert launch.install_command is not None
    assert f"opencode-ai@{OPENCODE_VERSION}" in launch.install_command


def test_config_routes_the_model_to_the_gateway_and_reads_the_key_from_the_env() -> None:
    """The config holds the gateway URL and an env reference for the key, never the key itself."""
    launch = SPEC.launch("m", _GATEWAY)

    text = launch.files[OPENCODE_CONFIG_FILE]
    provider = json.loads(text)["provider"]["app"]
    assert provider["options"] == {"baseURL": _GATEWAY.url, "apiKey": "{env:ASCENT_MODEL_KEY}"}
    assert "secret-key" not in text
    assert "secret-key" not in launch.run_command
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"
    assert '--model "app/$ASCENT_MODEL"' in launch.run_command
    assert '"$(cat "$ASCENT_TASK")"' in launch.run_command


@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
def test_every_effort_reaches_the_model_options_unchanged(effort: str) -> None:
    """With no declared levels, submit accepts every effort and the config sends it as given.

    Args:
        effort: A Skynet effort level.
    """
    _check_proposer_effort(BlackboxProposer(harness=BLACKBOX_HARNESS_OPENCODE), effort)

    config = json.loads(SPEC.launch("m", _GATEWAY, reasoning_effort=effort).files[OPENCODE_CONFIG_FILE])

    assert config["provider"]["app"]["models"]["m"]["options"] == {"reasoningEffort": effort}


def test_no_effort_keeps_the_opencode_default() -> None:
    """No effort leaves the model entry without options."""
    config = json.loads(SPEC.launch("m", _GATEWAY).files[OPENCODE_CONFIG_FILE])

    assert config["provider"]["app"]["models"]["m"] == {"name": "m"}


def test_launch_reads_the_harness_folder_so_the_step_accepts_it() -> None:
    """The OpenCode launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept it (SKY-1090)."""
    assert reads_harness_dir(SPEC)


def test_harness_entry_installs_then_writes_the_files_in_the_harness_folder() -> None:
    """The proposer entry installs OpenCode, writes its files under the harness folder, runs it, and holds no key."""
    spec = SPEC
    launch = spec.launch("m", _GATEWAY)

    script = harness_entry(spec, "m", _GATEWAY, None)

    assert "secret-key" not in script
    assert launch.install_command is not None
    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert "python3 -I -c " in script
    assert all(f'"{name}"' in script for name in launch.files)
    assert script.rstrip("\n").endswith(launch.run_command)


def test_run_ignores_repository_config_and_passes_the_config_as_content() -> None:
    """A repository ``opencode.json`` cannot change the provider: project config is off and the content wins."""
    launch = SPEC.launch("m", _GATEWAY)
    prefix, _, _ = launch.run_command.partition("opencode run ")

    assert "OPENCODE_DISABLE_PROJECT_CONFIG=true " in prefix
    assert 'OPENCODE_CONFIG_CONTENT="$(cat "$APP_HARNESS_DIR/opencode/opencode.json")" ' in prefix
    assert "secret-key" not in launch.run_command


def test_config_names_the_repository_agents_file_by_absolute_path() -> None:
    """With project config off, the config still loads the repository ``AGENTS.md`` through ``$PWD``."""
    launch = SPEC.launch("m", _GATEWAY)

    assert json.loads(launch.files[OPENCODE_CONFIG_FILE])["instructions"] == ["{env:PWD}/AGENTS.md"]
    assert 'PWD="$PWD" opencode run ' in launch.run_command
