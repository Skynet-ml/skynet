"""Tests for the Hermes Agent harness: registry entry, launch, install pin, protected build and output parsing."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import BLACKBOX_HARNESSES

from ..harness import GatewayConfig, _with_relay_config, build_launch, harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.hermes import (
    _WHEEL_FETCH,
    HERMES_BASE_URL_FILE,
    HERMES_CONFIG_FILE,
    HERMES_VERSION,
    SPEC,
)

_FAKE_UV = """#!/bin/sh
{ printf 'uv'; for a in "$@"; do printf ' [%s]' "$a"; done; printf '\\n'; } >> "$FAKE_LOG"
mkdir -p "$HOME/.local/bin"
printf '#!/bin/sh\\necho "Hermes Agent v0.19.0 (2026.7.20)"\\n' > "$HOME/.local/bin/hermes"
chmod +x "$HOME/.local/bin/hermes"
"""


def _fetch(tmp_path: Path, sha: str) -> subprocess.CompletedProcess[str]:
    """Run the install's wheel fetch on a local file URL.

    Args:
        tmp_path: Test folder.
        sha: Expected sha256 digest.

    Returns:
        The finished process.
    """
    source = tmp_path / "source.whl"
    source.write_bytes(b"wheel bytes")
    return subprocess.run(
        [sys.executable, "-I", "-c", _WHEEL_FETCH, source.as_uri(), sha, str(tmp_path / "out.whl")],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_registry_lists_hermes_after_goose_with_its_pin_and_plain_parser() -> None:
    """Hermes registers after goose and before cline, with the version token its ``--version`` prints."""
    assert REGISTRY["hermes"] is SPEC
    assert SPEC.binary == "hermes"
    assert HERMES_VERSION == "0.19.0"
    assert SPEC.version == "v0.19.0"
    assert SPEC.output_format == "plain"
    assert SPEC.position == 65
    ids = list(REGISTRY)
    assert ids.index("goose") < ids.index("hermes") < ids.index("cline")
    assert BLACKBOX_HARNESSES.index("goose") < BLACKBOX_HARNESSES.index("hermes") < BLACKBOX_HARNESSES.index("cline")


def test_wheel_fetch_keeps_a_matching_file_and_rejects_a_mismatch(tmp_path: Path) -> None:
    """The fetch writes the wheel only when its sha256 matches the pin."""
    good = _fetch(tmp_path, hashlib.sha256(b"wheel bytes").hexdigest())
    assert good.returncode == 0
    assert (tmp_path / "out.whl").read_bytes() == b"wheel bytes"
    (tmp_path / "out.whl").unlink()

    bad = _fetch(tmp_path, "0" * 64)
    assert bad.returncode != 0
    assert "sha256 mismatch" in bad.stderr
    assert not (tmp_path / "out.whl").exists()


def test_spec_declares_only_the_skynet_effort_levels() -> None:
    """Submit sees the seven Skynet levels Hermes accepts; ``ultra`` is not one of them."""
    assert SPEC.supported_efforts == ("none", "minimal", "low", "medium", "high", "xhigh", "max")
    assert "ultra" not in SPEC.supported_efforts


_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="gw-parent-key")
_BOX_URL = "http://127.0.0.1:9/v1"


def _write_step_files(tmp_path: Path, effort: str | None) -> None:
    """Run the proposer step's file writer for one Hermes launch with a fake box URL.

    Args:
        tmp_path: The folder that stands in for ``$APP_HARNESS_DIR``.
        effort: The run's reasoning effort.
    """
    launch = build_launch(SPEC, "m", _GATEWAY, effort)
    env = {"PATH": os.environ["PATH"], "APP_HARNESS_DIR": str(tmp_path), "ASCENT_MODEL_URL": _BOX_URL}
    subprocess.run(["sh", "-c", _with_relay_config("true", launch.files, _GATEWAY)], env=env, check=True, timeout=30)


def test_harness_entry_installs_hermes_and_reads_its_config_from_the_harness_folder(tmp_path: Path) -> None:
    """The step installs Hermes, writes its config under the harness folder with the box URL, and holds no key."""
    launch = build_launch(SPEC, "m", _GATEWAY, None)
    script = harness_entry(SPEC, "m", _GATEWAY, None)

    assert f"{{ {launch.install_command}; }} || exit $?" in script
    assert _GATEWAY.api_key not in script
    assert set(launch.files) == {HERMES_CONFIG_FILE, HERMES_BASE_URL_FILE}
    assert f'cp "$APP_HARNESS_DIR/{HERMES_CONFIG_FILE}" ' in launch.run_command
    assert f'"$(cat "$APP_HARNESS_DIR/{HERMES_BASE_URL_FILE}")"' in launch.run_command
    assert 'OPENAI_API_KEY="$ASCENT_MODEL_KEY"' in launch.run_command

    _write_step_files(tmp_path, None)
    assert (tmp_path / HERMES_BASE_URL_FILE).read_text(encoding="utf-8").strip() == _BOX_URL
    config = json.loads((tmp_path / HERMES_CONFIG_FILE).read_text(encoding="utf-8"))
    assert config["custom_providers"][0]["base_url"] == _BOX_URL


@pytest.mark.parametrize("effort", SPEC.supported_efforts or ())
def test_harness_entry_passes_each_declared_effort_to_hermes(tmp_path: Path, effort: str) -> None:
    """Each declared level reaches the written Hermes config unchanged.

    Args:
        tmp_path: The stand-in harness folder.
        effort: A declared Skynet level.
    """
    harness_entry(SPEC, "m", _GATEWAY, effort)
    _write_step_files(tmp_path, effort)

    config = json.loads((tmp_path / HERMES_CONFIG_FILE).read_text(encoding="utf-8"))
    assert config["agent"]["reasoning_effort"] == effort


def test_harness_entry_refuses_an_effort_hermes_does_not_declare() -> None:
    """An undeclared level stops the step build instead of a run with another effort."""
    with pytest.raises(ServiceError, match="ultra"):
        harness_entry(SPEC, "m", _GATEWAY, "ultra")


def test_hermes_launch_reads_the_harness_folder_and_keeps_the_key_out_of_its_files() -> None:
    """Staging and the step accept Hermes: its run reads ``$APP_HARNESS_DIR`` and no launch file holds the key."""
    launch = build_launch(SPEC, "m", _GATEWAY, None)

    assert reads_harness_dir(SPEC)
    assert all(_GATEWAY.api_key not in text for text in launch.files.values())


def test_protected_env_blanks_the_provider_keys_and_names_no_claude_code_token() -> None:
    """Blank the provider keys that Hermes reads, and name no Claude Code token (SKY-1218).

    No sandbox env carries a Claude Code token: the Mac app signs Claude Code in only from the login folder.
    """
    assert {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_TOKEN"} <= set(SPEC.protected_env)
    assert not any(name.startswith("CLAUDE_CODE") for name in SPEC.protected_env)
