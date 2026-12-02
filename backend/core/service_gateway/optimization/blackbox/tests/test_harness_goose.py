"""Tests for the Goose CLI harness: registry entry, pinned install, gateway-only launch, protected env and output parsing."""

from __future__ import annotations

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import (
    BLACKBOX_HARNESS_GOOSE,
    BlackboxProposer,
)

from ..harness import harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.base import GatewayConfig
from ..harnesses.goose import GOOSE_BASE_URL_FILE, GOOSE_MCP_URLS_FILE, GOOSE_THINKING_LEVELS
from ..service import _check_proposer_effort

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


def test_goose_declares_its_effort_levels_for_the_submit_check() -> None:
    """Declare goose's levels on its registry entry, so submit refuses the rest before paid work."""
    assert REGISTRY[BLACKBOX_HARNESS_GOOSE].supported_efforts == ("none", "low", "medium", "high", "max")


@pytest.mark.parametrize(("effort", "accepted"), [("high", True), (None, True), ("xhigh", False), ("minimal", False)])
def test_submit_check_uses_the_goose_levels(effort: str | None, accepted: bool) -> None:
    """Refuse at submit an effort goose has no level for, and accept a supported one or none."""
    proposer = BlackboxProposer(harness=BLACKBOX_HARNESS_GOOSE)
    if accepted:
        _check_proposer_effort(proposer, effort)
    else:
        with pytest.raises(ServiceError, match=f"goose proposer does not support the '{effort}' effort level"):
            _check_proposer_effort(proposer, effort)


def test_launch_files_live_in_the_harness_folder_and_hold_no_key() -> None:
    """Write the gateway and MCP urls under the harness folder, and read them back through it."""
    launch = REGISTRY[BLACKBOX_HARNESS_GOOSE].launch("m", _GATEWAY, mcp_servers=("docs",))

    assert launch.files == {
        GOOSE_BASE_URL_FILE: _GATEWAY.url,
        GOOSE_MCP_URLS_FILE: "https://gw.example/v1/mcp/docs\n",
    }
    assert list(launch.files) == ["goose/base_url", "goose/mcp_urls"]
    assert 'OPENAI_HOST="$(cat "$APP_HARNESS_DIR/goose/base_url")"' in launch.run_command
    assert '--with-streamable-http-extension "$(sed -n 1p "$APP_HARNESS_DIR/goose/mcp_urls")"' in launch.run_command
    assert 'OPENAI_API_KEY="$ASCENT_MODEL_KEY"' in launch.run_command
    assert "secret-key" not in launch.run_command
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"


@pytest.mark.parametrize("effort", GOOSE_THINKING_LEVELS)
def test_supported_level_reaches_the_thinking_setting(effort: str) -> None:
    """Pass each declared level to ``GOOSE_THINKING_EFFORT`` unchanged.

    Args:
        effort: A declared level.
    """
    launch = REGISTRY[BLACKBOX_HARNESS_GOOSE].launch("m", _GATEWAY, reasoning_effort=effort)

    assert launch.env["GOOSE_THINKING_EFFORT"] == effort


def test_launch_refuses_an_unsupported_level() -> None:
    """Refuse in the launch too a level that submit refuses."""
    with pytest.raises(ServiceError, match="Goose does not support effort 'xhigh'"):
        REGISTRY[BLACKBOX_HARNESS_GOOSE].launch("m", _GATEWAY, reasoning_effort="xhigh")


def test_launch_reads_the_harness_folder_so_the_step_accepts_it() -> None:
    """The Goose launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept it (SKY-1090)."""
    assert reads_harness_dir(REGISTRY["goose"])


def test_harness_entry_installs_then_writes_the_files_in_the_harness_folder() -> None:
    """The proposer entry installs Goose, writes its files under the harness folder, runs it, and holds no key."""
    spec = REGISTRY[BLACKBOX_HARNESS_GOOSE]
    launch = spec.launch("m", _GATEWAY)

    script = harness_entry(spec, "m", _GATEWAY, None)

    assert "secret-key" not in script
    assert launch.install_command is not None
    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert "python3 -I -c " in script
    assert all(f'"{name}"' in script for name in launch.files)
    assert script.rstrip("\n").endswith(launch.run_command)
