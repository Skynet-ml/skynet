"""Tests for the OpenCode V2 harness launch: harness-folder config, gateway-only model route and effort variants."""

from __future__ import annotations

import json

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESS_OPENCODE_V2, BlackboxProposer

from ..harness import harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.base import GatewayConfig
from ..harnesses.opencode_v2 import OPENCODE_V2_CONFIG_FILE, OPENCODE_V2_EFFORTS, SPEC
from ..service import _check_proposer_effort

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


def test_registry_lists_opencode_v2_with_its_pin_and_levels() -> None:
    """OpenCode V2 registers with the ``opencode2`` binary, its ``v``-prefixed pin and its three variants."""
    assert REGISTRY[BLACKBOX_HARNESS_OPENCODE_V2] is SPEC
    assert (SPEC.binary, SPEC.version, SPEC.output_format) == ("opencode2", "v2.2.7", "opencode")
    assert SPEC.supported_efforts == OPENCODE_V2_EFFORTS == ("low", "medium", "high")


def test_config_lives_in_the_harness_folder_and_the_run_names_it() -> None:
    """Write the config under the harness folder, and set ``OPENCODE_CONFIG`` over the protected empty value."""
    launch = SPEC.launch("m", _GATEWAY)

    assert list(launch.files) == [OPENCODE_V2_CONFIG_FILE] == ["opencode_v2/opencode.json"]
    assert 'OPENCODE_CONFIG="$APP_HARNESS_DIR/opencode_v2/opencode.json" ' in launch.run_command
    assert SPEC.protected_env["OPENCODE_CONFIG"] == ""
    assert SPEC.protected_env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "true"
    assert SPEC.protected_env["OPENCODE_CONFIG_PROJECT_DISABLE"] == "true"


def test_config_routes_the_model_to_the_gateway_and_reads_the_key_from_the_env() -> None:
    """The config holds the gateway URL and an env reference for the key, never the key itself."""
    launch = SPEC.launch("m", _GATEWAY)

    text = launch.files[OPENCODE_V2_CONFIG_FILE]
    provider = json.loads(text)["providers"]["app"]
    assert provider["settings"] == {"baseURL": _GATEWAY.url, "apiKey": "{env:ASCENT_MODEL_KEY}"}
    assert "secret-key" not in text
    assert "secret-key" not in launch.run_command
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"
    assert '--model "app/$ASCENT_MODEL" -- "$(cat "$ASCENT_TASK")" < /dev/null' in launch.run_command


@pytest.mark.parametrize("effort", OPENCODE_V2_EFFORTS)
def test_supported_effort_becomes_the_model_variant(effort: str) -> None:
    """Submit accepts each declared level, and the launch sends it as the ``#variant`` model suffix.

    Args:
        effort: A declared level.
    """
    _check_proposer_effort(BlackboxProposer(harness=BLACKBOX_HARNESS_OPENCODE_V2), effort)

    launch = SPEC.launch("m", _GATEWAY, reasoning_effort=effort)

    assert f'--model "app/$ASCENT_MODEL#{effort}"' in launch.run_command


@pytest.mark.parametrize("effort", ["none", "minimal", "xhigh", "max"])
def test_unsupported_effort_is_refused_at_submit_and_at_launch(effort: str) -> None:
    """Refuse a level V2 has no variant for, at submit and again in the launch.

    Args:
        effort: A level outside the declared ones.
    """
    with pytest.raises(ServiceError, match=f"opencode_v2 proposer does not support the '{effort}' effort level"):
        _check_proposer_effort(BlackboxProposer(harness=BLACKBOX_HARNESS_OPENCODE_V2), effort)
    with pytest.raises(ServiceError, match="does not support the effort"):
        SPEC.launch("m", _GATEWAY, reasoning_effort=effort)


def test_launch_reads_the_harness_folder_so_the_step_accepts_it() -> None:
    """The OpenCode V2 launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept it (SKY-1090)."""
    assert reads_harness_dir(SPEC)


def test_harness_entry_installs_then_writes_the_files_in_the_harness_folder() -> None:
    """The proposer entry installs OpenCode V2, writes its files under the harness folder, runs it, and holds no key."""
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
    """A repository ``opencode.json`` cannot change the provider: both project flags are on and the content wins."""
    launch = SPEC.launch("m", _GATEWAY)
    prefix, _, _ = launch.run_command.partition("opencode2 run ")

    assert "OPENCODE_CONFIG_PROJECT_DISABLE=true OPENCODE_DISABLE_PROJECT_CONFIG=true " in prefix
    assert 'OPENCODE_CONFIG_CONTENT="$(cat "$APP_HARNESS_DIR/opencode_v2/opencode.json")" ' in prefix
    assert "secret-key" not in launch.run_command


def test_config_names_the_repository_agents_file_by_absolute_path() -> None:
    """With project discovery off, the config still loads the repository ``AGENTS.md`` through ``$PWD``."""
    launch = SPEC.launch("m", _GATEWAY)

    assert json.loads(launch.files[OPENCODE_V2_CONFIG_FILE])["instructions"] == ["{env:PWD}/AGENTS.md"]
    assert 'PWD="$PWD" opencode2 run ' in launch.run_command
