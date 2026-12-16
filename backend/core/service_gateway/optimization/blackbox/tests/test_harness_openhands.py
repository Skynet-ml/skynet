"""Tests for the OpenHands harness: registry entry, pinned install, gateway-only launch, task file, final state, protected env and output parsing."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESS_OPENHANDS

from ..harness import GatewayConfig, build_launch, harness_entry, reads_harness_dir
from ..harnesses import REGISTRY, HarnessSpec
from ..harnesses.openhands import (
    OPENHANDS_BASE_URL_FILE,
    OPENHANDS_EFFORTS,
    SPEC,
)


def test_spec_declares_the_litellm_effort_levels() -> None:
    """Declare the pinned LiteLLM ``reasoning_effort`` levels, so submit refuses any other level (SKY-585)."""
    assert REGISTRY[BLACKBOX_HARNESS_OPENHANDS].supported_efforts == (
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
    )
    assert REGISTRY[BLACKBOX_HARNESS_OPENHANDS].supported_efforts == OPENHANDS_EFFORTS


# The wave-3 harness tests (SKY-1100) import _GATEWAY, _BOX_URL, _BOX_KEY and _run_entry from
# this module, so the five files share one copy of the harness entry run.
_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")


# The box's own model proxy URL and key. The proposer step sets them, and the harness entry must use them
# in place of the gateway URL and key that the launch got (SKY-1090).
_BOX_URL = "http://127.0.0.1:9/box"
_BOX_KEY = "box-key"


def _run_entry(spec: HarnessSpec, tmp_path: Path, effort: str | None) -> tuple[str, dict[str, str]]:
    """Run the harness entry with the install left out and an env dump in place of the agent.

    The run also checks that the box key is in no file that the entry writes under the harness folder.

    Args:
        spec: The harness under test.
        tmp_path: Test directory; the repository root and the harness folder live under it.
        effort: The run's reasoning effort, or ``None``.

    Returns:
        The entry script and the environment that the agent command gets.
    """
    launch = build_launch(spec, "m", _GATEWAY, effort)
    script = harness_entry(spec, "m", _GATEWAY, effort)
    install = f"{{ {launch.install_command}; }} || exit $?\n"
    assert install in script
    # A harness whose output says why the model stopped runs inside the cut-reply check (SKY-1222).
    assert f" || exit $?\n{launch.run_command}\n" in script
    dump = tmp_path / "env.json"
    dry = script.replace(install, "").replace(
        f"{launch.run_command}\n",
        f"python3 -c 'import json,os; print(json.dumps(dict(os.environ)))' > {shlex.quote(str(dump))}\n",
        1,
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
    written = [path for path in (tmp_path / "harness").rglob("*") if path.is_file()]
    assert written
    for path in written:
        assert _BOX_KEY not in path.read_text(), path
    return script, json.loads(dump.read_text())


def test_harness_entry_writes_the_base_url_under_the_harness_folder(tmp_path: Path) -> None:
    """The entry has the install line, puts the box URL in the harness folder and keeps the key out of the script.

    Args:
        tmp_path: Test directory; the repository root and the harness folder live under it.
    """
    script, env = _run_entry(SPEC, tmp_path, "high")

    assert _GATEWAY.api_key not in script
    assert _GATEWAY.url not in env.values()
    assert env["ASCENT_MODEL_URL"] == _BOX_URL
    assert env["ASCENT_MODEL_KEY"] == _BOX_KEY
    assert list((tmp_path / "repo").iterdir()) == []
    assert (tmp_path / "harness" / OPENHANDS_BASE_URL_FILE).read_text() == _BOX_URL
    assert 'LLM_BASE_URL="$(cat "$APP_HARNESS_DIR/openhands/base_url")"' in script
    assert "--config-file" in script
    assert "openhands-ai==1.6.0" in script
    assert env["AGENT_ENABLE_MCP"] == "false"
    assert env["OPENAI_API_KEY"] == ""
    with pytest.raises(ServiceError, match="max"):
        harness_entry(SPEC, "m", _GATEWAY, "max")


def test_launch_reads_the_harness_folder_so_staging_and_the_step_accept_it() -> None:
    """The OpenHands launch reads ``$APP_HARNESS_DIR``, so staging and the harness step accept the harness (SKY-1090)."""
    assert reads_harness_dir(SPEC)
