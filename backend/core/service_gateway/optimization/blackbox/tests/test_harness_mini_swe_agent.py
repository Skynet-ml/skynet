"""Tests for the mini-swe-agent harness: registry entry, pinned install, gateway-only launch, protected env and output parsing."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from core.api.model_catalog import REASONING_EFFORTS
from core.exceptions import ServiceError
from core.models.blackbox import (
    BLACKBOX_HARNESS_MINI_SWE_AGENT,
    BlackboxProposer,
)

from ..harness import GatewayConfig, build_launch, harness_entry
from ..harnesses import REGISTRY
from ..harnesses.mini_swe_agent import (
    MINI_SWE_AGENT_CONFIG_FILE,
    MINI_SWE_AGENT_EFFORTS,
    MINI_SWE_AGENT_HELPER_ENV,
    SPEC,
)
from ..service import _check_proposer_effort

# mini-swe-agent is not a backend dependency. When it is installed, a test
# checks its real built-in config and model class against the gateway.
try:
    from minisweagent.config import builtin_config_dir, get_config_from_spec
    from minisweagent.models import get_model
    from minisweagent.utils.serialize import recursive_merge
except ImportError:
    builtin_config_dir = get_config_from_spec = get_model = recursive_merge = None

# Stand-in for uv: ``tool dir`` names the tool folder, and ``tool install``
# puts a fake tool Python there that reports the pinned version.
_FAKE_UV = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "tool dir") echo "${FAKE_TOOL_DIR:-$HOME/uv-tools}" ;;
  "tool install")
    mkdir -p "$HOME/uv-tools/mini-swe-agent/bin"
    printf '#!/bin/sh\\necho 2.4.6\\n' > "$HOME/uv-tools/mini-swe-agent/bin/python"
    chmod +x "$HOME/uv-tools/mini-swe-agent/bin/python" ;;
esac
"""


def test_spec_declares_every_skynet_effort_level() -> None:
    """Declare all of Skynet's effort levels, so submit offers and checks exactly these."""
    assert REGISTRY[BLACKBOX_HARNESS_MINI_SWE_AGENT].supported_efforts == REASONING_EFFORTS
    assert MINI_SWE_AGENT_EFFORTS == REASONING_EFFORTS


@pytest.mark.parametrize(("effort", "accepted"), [(None, True), ("max", True), ("none", True), ("ultra", False)])
def test_submit_checks_the_effort_before_paid_work(effort: str | None, accepted: bool) -> None:
    """Accept a declared level or no level at submit, and refuse any other before the run reserves budget."""
    proposer = BlackboxProposer(harness=BLACKBOX_HARNESS_MINI_SWE_AGENT)
    if accepted:
        _check_proposer_effort(proposer, effort)
    else:
        with pytest.raises(ServiceError, match="does not support the 'ultra' effort level"):
            _check_proposer_effort(proposer, effort)


_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


# The box's own model proxy URL and key. The proposer step sets them, and the harness entry must use them
# in place of the gateway URL and key that the launch got (SKY-1090).
_BOX_URL = "http://127.0.0.1:9/box"
_BOX_KEY = "box-key"


def _run_entry(tmp_path: Path, effort: str | None) -> tuple[str, dict[str, str]]:
    """Run the harness entry with the install left out and an env dump in place of the agent.

    Args:
        tmp_path: Test directory; the repository root and the harness folder live under it.
        effort: The run's reasoning effort, or ``None``.

    Returns:
        The entry script and the environment that the agent command gets.
    """
    launch = build_launch(SPEC, "m", _GATEWAY, effort)
    script = harness_entry(SPEC, "m", _GATEWAY, effort)
    install = f"{{ {launch.install_command}; }} || exit $?\n"
    assert install in script
    assert script.endswith(f" && {launch.run_command}\n")
    dump = tmp_path / "env.json"
    dry = script.replace(install, "").removesuffix(f"{launch.run_command}\n") + (
        f"python3 -c 'import json,os; print(json.dumps(dict(os.environ)))' > {shlex.quote(str(dump))}\n"
    )
    bin_dir = tmp_path / "entry-bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    (tmp_path / "repo").mkdir()
    result = subprocess.run(
        ["bash", "-c", dry],
        cwd=tmp_path / "repo",
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
            "APP_HARNESS_DIR": str(tmp_path / "harness"),
            "ASCENT_MODEL": "m",
            "ASCENT_MODEL_URL": _BOX_URL,
            "ASCENT_MODEL_KEY": _BOX_KEY,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return script, json.loads(dump.read_text())


def test_harness_entry_writes_the_config_under_the_harness_folder(tmp_path: Path) -> None:
    """The entry installs mini, puts the config with the box URL in the harness folder and exports the helper intact.

    Args:
        tmp_path: Test directory; the repository root and the harness folder live under it.
    """
    script, env = _run_entry(tmp_path, "high")

    assert _GATEWAY.api_key not in script
    assert _GATEWAY.url not in env.values()
    assert env["ASCENT_MODEL_URL"] == _BOX_URL
    assert env["ASCENT_MODEL_KEY"] == _BOX_KEY
    assert list((tmp_path / "repo").iterdir()) == []
    config = (tmp_path / "harness" / MINI_SWE_AGENT_CONFIG_FILE).read_text()
    assert _BOX_URL in config
    assert "high" in config
    assert '-c "$APP_HARNESS_DIR/mini_swe_agent/config.yaml"' in script
    assert env[MINI_SWE_AGENT_HELPER_ENV] == SPEC.launch("m", _GATEWAY).env[MINI_SWE_AGENT_HELPER_ENV]
    assert env["MSWEA_CONFIGURED"] == "true"
    with pytest.raises(ServiceError, match="ultra"):
        harness_entry(SPEC, "m", _GATEWAY, "ultra")
