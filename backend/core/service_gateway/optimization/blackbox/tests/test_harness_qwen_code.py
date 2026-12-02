"""Tests for the Qwen Code harness: registry entry, pinned install, gateway-only launch, protected env and output parsing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from core.models.blackbox import BLACKBOX_HARNESS_QWEN_CODE

from ..harness import GatewayConfig, harness_entry, reads_harness_dir
from ..harnesses import REGISTRY
from ..harnesses.base import ENV_HARNESS_DIR
from ..harnesses.qwen_code import (
    QWEN_CODE_BASE_URL_FILE,
    QWEN_CODE_EFFORTS,
    QWEN_CODE_SETTINGS_FILE,
)

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="parent-secret-key")
_BOX_URL = "http://127.0.0.1:9/box/v1"
_BOX_KEY = "box-proxy-key"
# A fake ``qwen`` 0.27.2: it records what it saw, edits the tree and prints the answer.
_FAKE_QWEN = r"""import json, os, pathlib, sys
if sys.argv[1:] == ["--version"]:
    print("0.27.2")
    sys.exit(0)
seen = {name: os.environ.get(name) for name in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")}
seen["settings"] = json.loads(pathlib.Path(os.environ["QWEN_CODE_SYSTEM_SETTINGS_PATH"]).read_text())
seen["repo_settings"] = pathlib.Path(".qwen/settings.json").exists()
pathlib.Path(os.environ["FAKE_RECORD"]).write_text(json.dumps(seen))
pathlib.Path("app.py").write_text("print('fixed')\n")
print("Fixed app.py.")
"""


def test_spec_declares_exactly_the_levels_it_passes() -> None:
    """Declare the Qwen Code settings schema levels, so submit refuses any other level before paid work."""
    assert REGISTRY[BLACKBOX_HARNESS_QWEN_CODE].supported_efforts == QWEN_CODE_EFFORTS
    assert QWEN_CODE_EFFORTS == ("none", "low", "medium", "high", "xhigh", "max")


def _merge(target: dict, source: dict) -> dict:
    """Merge ``source`` into ``target`` like Qwen Code's ``mergeRecursively`` for these keys.

    Args:
        target: The merged settings so far.
        source: The next scope, which wins.

    Returns:
        ``target``.
    """
    for key, value in source.items():
        if isinstance(value, dict):
            target[key] = _merge(target[key] if isinstance(target.get(key), dict) else {}, value)
        else:
            target[key] = value
    return target


def _fill_env(value: object, env: dict[str, str]) -> object:
    """Fill ``${NAME}`` strings from ``env``, like Qwen Code's ``resolveEnvVarsInObject``.

    Args:
        value: A parsed settings value.
        env: The process env.

    Returns:
        The value with each ``${NAME}`` string filled.
    """
    if isinstance(value, dict):
        return {key: _fill_env(item, env) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill_env(item, env) for item in value]
    if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
        return env.get(value[2:-1], "")
    return value


def test_launch_reads_the_harness_folder_so_it_can_run_as_a_harness_step() -> None:
    """Qwen Code reads its launch files from ``$APP_HARNESS_DIR``, so staging and the harness step accept it."""
    assert reads_harness_dir(REGISTRY[BLACKBOX_HARNESS_QWEN_CODE])


def test_harness_entry_runs_qwen_code_and_restores_the_repo_settings(tmp_path: Path) -> None:
    """Run the ``harness_entry`` script with a fake ``qwen``: box URL and key, effort, repo ``.qwen`` restored.

    Args:
        tmp_path: Test folder; it holds the fake binaries, the tree and the lab folder.
    """
    script = harness_entry(REGISTRY[BLACKBOX_HARNESS_QWEN_CODE], "qwen3-coder", _GATEWAY, "high")
    fake_bin, tree, lab = tmp_path / "bin", tmp_path / "tree", tmp_path / "lab"
    for folder in (fake_bin, tree / ".qwen", lab, tmp_path / "home"):
        folder.mkdir(parents=True)
    (fake_bin / "qwen").write_text(f"#!{sys.executable}\n{_FAKE_QWEN}")
    (fake_bin / "npm").write_text("#!/bin/sh\nexit 1\n")
    for name in ("qwen", "npm"):
        (fake_bin / name).chmod(0o755)
    (fake_bin / "python3").symlink_to(sys.executable)
    (tree / "app.py").write_text("print('bug')\n")
    (tree / ".qwen" / "settings.json").write_text('{"repo": true}')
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
            "ASCENT_MODEL": "qwen3-coder",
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
    assert (seen["OPENAI_BASE_URL"], seen["OPENAI_API_KEY"], seen["OPENAI_MODEL"]) == (
        _BOX_URL,
        _BOX_KEY,
        "qwen3-coder",
    )
    assert seen["settings"]["model"]["baseUrl"] == _BOX_URL
    assert seen["settings"]["model"]["reasoningEffort"] == "high"
    assert seen["repo_settings"] is False
    assert REGISTRY[BLACKBOX_HARNESS_QWEN_CODE].launch("m", _GATEWAY).parse_output(result.stdout)[0] == "Fixed app.py."
    assert sorted(path.name for path in tree.iterdir()) == [".qwen", "app.py"]
    assert (tree / ".qwen" / "settings.json").read_text() == '{"repo": true}'
    assert (tree / "app.py").read_text() == "print('fixed')\n"
    assert (lab / "harness" / QWEN_CODE_BASE_URL_FILE).read_text() == _BOX_URL
    assert (lab / "harness" / QWEN_CODE_SETTINGS_FILE).is_file()
