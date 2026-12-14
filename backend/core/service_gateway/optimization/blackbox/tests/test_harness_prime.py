"""Tests for the Prime Agent harness effort levels: the spec declares Pi's levels, and each one passes unchanged."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import litellm
import pytest

from core.models.blackbox import BLACKBOX_HARNESS_PRIME

from ..harness import GatewayConfig, _with_relay_config, build_launch, harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.pi import PI_EFFORTS
from ..harnesses.prime import SPEC

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="k")
_MODELS_FILE = "prime/models.json"


def test_spec_declares_the_pi_thinking_levels() -> None:
    """Prime Agent 0.9.7 bundles Pi's level list and clamp, so it declares the same levels."""
    assert REGISTRY[BLACKBOX_HARNESS_PRIME] is SPEC
    assert SPEC.supported_efforts == PI_EFFORTS


@pytest.mark.parametrize("effort", PI_EFFORTS)
def test_declared_effort_reaches_the_gateway_unchanged(effort: str) -> None:
    """Each level selects its own Prime Agent level and maps back to the same wire value.

    Args:
        effort: A declared Skynet level.
    """
    launch = SPEC.launch("m", _GATEWAY, reasoning_effort=effort)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    level = "off" if effort == "none" else effort
    assert entry["thinkingLevelMap"] == {level: effort}
    assert f'--model "$ASCENT_MODEL:{level}"' in launch.run_command


@pytest.mark.parametrize("effort", [None, ""])
def test_no_effort_keeps_the_prime_agent_default(effort: str | None) -> None:
    """No effort sends no level map and no thinking suffix, so Prime Agent keeps its default.

    Args:
        effort: No choice.
    """
    launch = SPEC.launch("m", _GATEWAY, reasoning_effort=effort)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    assert "thinkingLevelMap" not in entry
    assert entry["reasoning"] is False
    assert '--model "$ASCENT_MODEL"' in launch.run_command


def test_prime_gets_the_same_model_limits_as_pi(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prime Agent reuses Pi's models.json entry, so a known model gets its own limits there too (SKY-1170).

    Args:
        monkeypatch: Puts one model into LiteLLM's table.
    """
    monkeypatch.setitem(
        litellm.model_cost, "openrouter/lab/big-window", {"max_input_tokens": 1_000_000, "max_output_tokens": 64_000}
    )

    known = json.loads(SPEC.launch("lab/big-window", _GATEWAY).files[_MODELS_FILE])["providers"]["app"]["models"][0]
    unknown = json.loads(SPEC.launch("lab/unknown", _GATEWAY).files[_MODELS_FILE])["providers"]["app"]["models"][0]

    assert (known["contextWindow"], known["maxTokens"]) == (1_000_000, 64_000)
    assert (unknown["contextWindow"], unknown["maxTokens"]) == (200_000, 32_000)


_ENTRY_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="gw-parent-key")
_BOX_URL = "http://127.0.0.1:9/v1"


def test_harness_entry_installs_prime_and_reads_its_models_from_the_harness_folder(tmp_path: Path) -> None:
    """The step installs Prime Agent, writes models.json under the harness folder with the box URL, and holds no key.

    Args:
        tmp_path: The folder that stands in for ``$APP_HARNESS_DIR``.
    """
    launch = build_launch(SPEC, "m", _ENTRY_GATEWAY, "high")
    script = harness_entry(SPEC, "m", _ENTRY_GATEWAY, "high")

    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert _ENTRY_GATEWAY.api_key not in script
    assert list(launch.files) == [_MODELS_FILE]
    assert 'PRIME_AGENT_CODING_AGENT_DIR="$APP_HARNESS_DIR/prime" ' in launch.run_command

    env = {"PATH": os.environ["PATH"], "APP_HARNESS_DIR": str(tmp_path), "ASCENT_MODEL_URL": _BOX_URL}
    subprocess.run(
        ["sh", "-c", _with_relay_config("true", launch.files, _ENTRY_GATEWAY)], env=env, check=True, timeout=30
    )
    provider = json.loads((tmp_path / _MODELS_FILE).read_text(encoding="utf-8"))["providers"]["app"]
    assert provider["baseUrl"] == _BOX_URL
    assert provider["models"][0]["thinkingLevelMap"] == {"high": "high"}


@pytest.mark.parametrize("effort", SPEC.supported_efforts or ())
def test_harness_entry_passes_each_declared_effort_to_prime(effort: str) -> None:
    """Each declared level reaches the step script's run as its own Prime Agent level.

    Prime Agent itself refuses no level, so submit refuses an undeclared one through ``supported_efforts``.

    Args:
        effort: A declared Skynet level.
    """
    level = "off" if effort == "none" else effort
    assert f'--model "$ASCENT_MODEL:{level}"' in harness_entry(SPEC, "m", _ENTRY_GATEWAY, effort)


def test_prime_launch_reads_the_harness_folder_and_keeps_the_key_out_of_its_files() -> None:
    """Staging and the step accept Prime Agent: its run reads ``$APP_HARNESS_DIR`` and no launch file holds the key."""
    launch = build_launch(SPEC, "m", _ENTRY_GATEWAY, None)

    assert reads_harness_dir(SPEC)
    assert all(_ENTRY_GATEWAY.api_key not in text for text in launch.files.values())
