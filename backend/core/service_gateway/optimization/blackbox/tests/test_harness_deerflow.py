"""Tests for the DeerFlow harness: gateway-only launch, pins, protected mode and output parsing."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from ..harness import GatewayConfig, _with_relay_config, build_launch, harness_entry, reads_harness_dir
from ..harness_bridge import parse_pi_output
from ..harnesses.deerflow import CONFIG_FILE, RUNNER_FILE, SPEC

# Synthetic stdout of one runner turn: DeerFlow log noise around the single
# Pi-shaped event the runner prints. No real model, key or account produced it.
_RECORDED_STDOUT = "\n".join(
    [
        "INFO deerflow.config: loaded config.yaml",
        "not json at all",
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Fixed the off-by-one in pager.py; tests pass."}],
                    "usage": {"input": 2210, "output": 388},
                },
            }
        ),
        "",
    ]
)


def test_parser_reads_the_recorded_runner_output() -> None:
    """Turn the recorded runner stdout into the answer and token counts."""
    assert parse_pi_output(_RECORDED_STDOUT) == (
        "Fixed the off-by-one in pager.py; tests pass.",
        {"input_tokens": 2210, "output_tokens": 388},
    )


_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="gw-parent-key")
_BOX_URL = "http://127.0.0.1:9/v1"


def _write_step_files(tmp_path: Path, effort: str | None) -> None:
    """Run the proposer step's file writer for one DeerFlow launch with a fake box URL.

    Args:
        tmp_path: The folder that stands in for ``$APP_HARNESS_DIR``.
        effort: The run's reasoning effort.
    """
    launch = build_launch(SPEC, "m", _GATEWAY, effort)
    env = {"PATH": os.environ["PATH"], "APP_HARNESS_DIR": str(tmp_path), "ASCENT_MODEL_URL": _BOX_URL}
    subprocess.run(["sh", "-c", _with_relay_config("true", launch.files, _GATEWAY)], env=env, check=True, timeout=30)


def test_harness_entry_installs_deerflow_and_runs_it_from_the_harness_folder(tmp_path: Path) -> None:
    """The step installs DeerFlow and writes the runner and config under the harness folder with the box URL."""
    launch = build_launch(SPEC, "m", _GATEWAY, None)
    script = harness_entry(SPEC, "m", _GATEWAY, None)

    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert _GATEWAY.api_key not in script
    assert set(launch.files) == {CONFIG_FILE, RUNNER_FILE}
    assert launch.run_command.endswith(f'"$APP_HARNESS_DIR/{RUNNER_FILE}"')

    _write_step_files(tmp_path, None)
    config = json.loads((tmp_path / CONFIG_FILE).read_text(encoding="utf-8"))
    assert config["models"][0]["base_url"] == _BOX_URL
    runner = (tmp_path / RUNNER_FILE).read_text(encoding="utf-8")
    compile(runner, RUNNER_FILE, "exec")
    # The runner refuses a config whose URL differs from its own, so both must get the box URL.
    assert f"GATEWAY_URL = {_BOX_URL!r}" in runner
    assert f"CONFIG_FILE = Path(os.environ['APP_HARNESS_DIR']) / {CONFIG_FILE!r}" in runner


@pytest.mark.parametrize("effort", ["none", "low", "high", "max"])
def test_harness_entry_passes_any_effort_to_deerflow(tmp_path: Path, effort: str) -> None:
    """DeerFlow declares no effort list, so each effort reaches the gateway unchanged.

    Args:
        tmp_path: The stand-in harness folder.
        effort: The run's reasoning effort.
    """
    assert SPEC.supported_efforts is None
    harness_entry(SPEC, "m", _GATEWAY, effort)
    _write_step_files(tmp_path, effort)

    entry = json.loads((tmp_path / CONFIG_FILE).read_text(encoding="utf-8"))["models"][0]
    assert entry["reasoning_effort"] == effort
    assert entry["supports_reasoning_effort"] is True


def test_deerflow_launch_reads_the_harness_folder_and_keeps_the_key_out_of_its_files() -> None:
    """Staging and the step accept DeerFlow: its run reads ``$APP_HARNESS_DIR`` and no launch file holds the key."""
    launch = build_launch(SPEC, "m", _GATEWAY, None)

    assert reads_harness_dir(SPEC)
    assert all(_GATEWAY.api_key not in text for text in launch.files.values())
