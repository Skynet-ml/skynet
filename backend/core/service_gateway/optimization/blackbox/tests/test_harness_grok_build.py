"""Tests for the Grok Build CLI harness: registry entry, pinned install, gateway-only launch, effort and output parsing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.exceptions import ServiceError
from core.models.blackbox import (
    BLACKBOX_HARNESS_GROK_BUILD,
    BlackboxProposer,
)

from ..harness import GatewayConfig, harness_entry, reads_harness_dir
from ..harness_bridge import parse_pi_output
from ..harnesses import REGISTRY
from ..harnesses.base import ENV_HARNESS_DIR
from ..harnesses.grok_build import GROK_CONFIG_FILE, GROK_EFFORTS, GROK_SHA256
from ..service import _check_proposer_effort

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="parent-secret-key")
_BOX_URL = "http://127.0.0.1:9/box/v1"
_BOX_KEY = "box-proxy-key"
# A fake ``grok`` 1.0.77: it records what it saw, edits the tree, writes the
# session history and streams a finished turn.
_FAKE_GROK = r"""import json, os, pathlib, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("1.0.77")
    sys.exit(0)
home = pathlib.Path(os.environ["HOME"])
seen = {"argv": args, "key": os.environ.get("ASCENT_MODEL_KEY")}
seen["config"] = (home / ".grok" / "config.toml").read_text()
pathlib.Path(os.environ["FAKE_RECORD"]).write_text(json.dumps(seen))
pathlib.Path("app.py").write_text("print('fixed')\n")
session = args[args.index("--session-id") + 1]
history = home / ".grok" / "sessions" / "ws" / session / "chat_history.jsonl"
history.parent.mkdir(parents=True)
history.write_text(json.dumps({"type": "assistant", "content": "Fixed app.py."}) + "\n")
usage = {"input_tokens": 7, "output_tokens": 3}
print(json.dumps({"type": "end", "stopReason": "end_turn", "usage": usage}))
"""


def test_pinned_digests_are_the_release_binaries() -> None:
    """Pin the sha256 of the 1.0.77 Linux binaries, taken from xAI's downloads on 2026-11-10."""
    assert GROK_SHA256 == {
        "x86_64": "b702950aa5827d855e493278ab6215a4e0f5bceb5bba6c6243a9f55cdd143b0a",
        "aarch64": "b30eee14a656124ef3c9da8577b5e783ef2cffabeb2b679c5c49633e77eed574",
    }


def test_submit_accepts_only_the_declared_grok_efforts() -> None:
    """Declare Grok's levels on the spec, so submit refuses any other level before paid work."""
    proposer = BlackboxProposer(harness=BLACKBOX_HARNESS_GROK_BUILD)

    assert REGISTRY[BLACKBOX_HARNESS_GROK_BUILD].supported_efforts == GROK_EFFORTS
    for effort in (*GROK_EFFORTS, None):
        _check_proposer_effort(proposer, effort)
    with pytest.raises(ServiceError, match="grok_build proposer does not support the 'turbo' effort level"):
        _check_proposer_effort(proposer, "turbo")


def test_launch_reads_the_harness_folder_so_it_can_run_as_a_harness_step() -> None:
    """Grok Build reads its launch files from ``$APP_HARNESS_DIR``, so staging and the harness step accept it."""
    assert reads_harness_dir(REGISTRY[BLACKBOX_HARNESS_GROK_BUILD])


def test_harness_entry_runs_grok_in_the_tree_with_its_config_outside(tmp_path: Path) -> None:
    """Run the ``harness_entry`` script with a fake ``grok``: box URL and key, effort, tree edit, no config in the tree.

    Args:
        tmp_path: Test folder; it holds the fake binaries, the tree and the lab folder.
    """
    script = harness_entry(REGISTRY[BLACKBOX_HARNESS_GROK_BUILD], "grok-4", _GATEWAY, "high")
    fake_bin, tree, lab = tmp_path / "bin", tmp_path / "tree", tmp_path / "lab"
    for folder in (fake_bin, tree, lab, tmp_path / "home"):
        folder.mkdir()
    (fake_bin / "grok").write_text(f"#!{sys.executable}\n{_FAKE_GROK}")
    (fake_bin / "curl").write_text("#!/bin/sh\nexit 1\n")
    for name in ("grok", "curl"):
        (fake_bin / name).chmod(0o755)
    (fake_bin / "python3").symlink_to(sys.executable)
    (tree / "app.py").write_text("print('bug')\n")
    (lab / "task.md").write_text("Fix app.py.\n")
    record = tmp_path / "record.json"

    result = subprocess.run(
        ["sh", "-c", script],
        cwd=tree,
        env={
            "PATH": f"{fake_bin}{os.pathsep}{os.defpath}",
            "HOME": str(tmp_path / "home"),
            ENV_HARNESS_DIR: str(lab / "harness"),
            "ASCENT_TASK": str(lab / "task.md"),
            "ASCENT_MODEL": "grok-4",
            "ASCENT_MODEL_URL": _BOX_URL,
            "ASCENT_MODEL_KEY": _BOX_KEY,
            "FAKE_RECORD": str(record),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert _GATEWAY.api_key not in script
    seen = json.loads(record.read_text())
    assert seen["key"] == _BOX_KEY
    assert f'base_url = "{_BOX_URL}"' in seen["config"]
    assert _GATEWAY.url not in seen["config"]
    argv = seen["argv"]
    assert argv[argv.index("--model") + 1] == "grok-4"
    assert argv[argv.index("--reasoning-effort") + 1] == "high"
    assert "--single=Fix app.py." in argv
    assert parse_pi_output(result.stdout) == ("Fixed app.py.", {"input_tokens": 7, "output_tokens": 3})
    assert sorted(path.name for path in tree.iterdir()) == ["app.py"]
    assert (tree / "app.py").read_text() == "print('fixed')\n"
    assert (lab / "harness" / GROK_CONFIG_FILE).is_file()
