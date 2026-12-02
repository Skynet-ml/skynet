"""Tests for the Cline CLI harness: registry entry, gateway-only launch, protected env and output parsing."""

from __future__ import annotations

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import (
    BLACKBOX_HARNESS_CLINE,
    BlackboxProposer,
)

from ..harness import harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.base import GatewayConfig
from ..harnesses.cline import CLINE_BASE_URL_FILE, CLINE_MCP_SETTINGS_FILE, CLINE_THINKING_LEVELS
from ..service import _check_proposer_effort

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


def test_supported_levels_are_the_pinned_release_thinking_levels() -> None:
    """Declare exactly the ``--thinking`` levels of Cline 3.0.74, on the spec the submit check reads."""
    assert CLINE_THINKING_LEVELS == ("none", "low", "medium", "high", "xhigh")
    assert REGISTRY[BLACKBOX_HARNESS_CLINE].supported_efforts == CLINE_THINKING_LEVELS


@pytest.mark.parametrize("effort", [None, "none", "low", "medium", "high", "xhigh"])
def test_submit_accepts_the_supported_levels(effort: str | None) -> None:
    """Let a Cline proposer submit with no effort or a level Cline supports."""
    _check_proposer_effort(BlackboxProposer(harness=BLACKBOX_HARNESS_CLINE), effort)


@pytest.mark.parametrize("effort", ["minimal", "max", "High"])
def test_submit_refuses_an_unsupported_level_before_paid_work(effort: str) -> None:
    """Refuse at submit a level Cline does not support, before the run reserves budget."""
    with pytest.raises(ServiceError, match=f"cline proposer does not support the '{effort}' effort level"):
        _check_proposer_effort(BlackboxProposer(harness=BLACKBOX_HARNESS_CLINE), effort)


def test_launch_files_live_in_the_harness_folder_and_hold_no_key() -> None:
    """Write the gateway URL and MCP settings under the harness folder, and read them back through it."""
    launch = REGISTRY[BLACKBOX_HARNESS_CLINE].launch("m", _GATEWAY, mcp_servers=("docs",))

    assert launch.files == {
        CLINE_BASE_URL_FILE: _GATEWAY.url,
        CLINE_MCP_SETTINGS_FILE: (
            '{"mcpServers": {"docs": {"type": "streamableHttp", "url": "https://gw.example/v1/mcp/docs"}}}'
        ),
    }
    assert list(launch.files) == ["cline/base_url", "cline/mcp_settings.json"]
    assert '--baseurl "$(cat "$APP_HARNESS_DIR/cline/base_url")"' in launch.run_command
    assert 'cp "$APP_HARNESS_DIR/cline/mcp_settings.json" "$CLINE_MCP_SETTINGS_PATH"' in launch.run_command
    assert "secret-key" not in launch.run_command
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"


@pytest.mark.parametrize("effort", CLINE_THINKING_LEVELS)
def test_supported_level_reaches_the_thinking_flag(effort: str) -> None:
    """Pass each declared level to ``--thinking`` unchanged.

    Args:
        effort: A declared level.
    """
    launch = REGISTRY[BLACKBOX_HARNESS_CLINE].launch("m", _GATEWAY, reasoning_effort=effort)

    assert f"--yolo --thinking {effort} -- " in launch.run_command


def test_launch_refuses_an_unsupported_level() -> None:
    """Refuse in the launch too a level that submit refuses."""
    with pytest.raises(ServiceError, match="Cline does not support the effort level 'max'"):
        REGISTRY[BLACKBOX_HARNESS_CLINE].launch("m", _GATEWAY, reasoning_effort="max")


def test_launch_reads_the_harness_folder_so_the_step_accepts_it() -> None:
    """The Cline launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept it (SKY-1090)."""
    assert reads_harness_dir(REGISTRY["cline"])


def test_harness_entry_installs_then_writes_the_files_in_the_harness_folder() -> None:
    """The proposer entry installs Cline, writes its files under the harness folder, runs it, and holds no key."""
    spec = REGISTRY[BLACKBOX_HARNESS_CLINE]
    launch = spec.launch("m", _GATEWAY)

    script = harness_entry(spec, "m", _GATEWAY, None)

    assert "secret-key" not in script
    assert launch.install_command is not None
    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert "python3 -I -c " in script
    assert all(f'"{name}"' in script for name in launch.files)
    assert script.rstrip("\n").endswith(launch.run_command)
