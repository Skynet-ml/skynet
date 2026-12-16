"""Tests for the Antigravity CLI harness: no key, the mounted login's agy, and the final answer (SKY-1217)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from core.models.blackbox import BLACKBOX_HARNESS_ANTIGRAVITY_CLI, BlackboxProposer
from core.sandbox.grants import Grant

from .. import loop_tools
from ..harness import ENV_API_KEY, GatewayConfig, harness_entry, reads_harness_dir
from ..harness_bridge import parse_plain_output
from ..harnesses import REGISTRY
from ..harnesses.antigravity_cli import HARNESS_ID, INPUT_FILE, LOGIN_HOME, OUTPUT_FILE, SETTINGS_FILE, SPEC
from ..harnesses.base import ENV_HARNESS_DIR
from ..protocol import RepoSeed
from ..sandbox_contract import CommandResult

# A subscription run has no gateway key; the URL is only the entry's fallback, which agy never reads.
_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="")
# A stand-in for agy: it records its HOME, argv and stdin, then prints a synthetic stream-json turn.
_FAKE_AGY = """
import json, os, sys
record = {"home": os.environ["HOME"], "argv": sys.argv[1:], "stdin": sys.stdin.read()}
open(os.environ["FAKE_AGY_RECORD"], "w").write(json.dumps(record))
print(json.dumps({"event": "message", "text": "working"}))
if os.environ.get("FAKE_AGY_FAIL"):
    print("agy: not signed in")
    sys.exit(3)
print(json.dumps({"event": "result", "result": {"response": "Patched the bug.", "usage": {"input_tokens": 5}}}))
"""


def _run_entry(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess, dict, Path]:
    """Run the harness entry in a fake box whose login home holds a fake agy.

    Args:
        tmp_path: Pytest's temporary folder.
        **env: More step env.

    Returns:
        The finished process, the fake agy's record, and the harness folder.
    """
    script = harness_entry(SPEC, "ignored-model", _GATEWAY, None).replace(LOGIN_HOME, str(tmp_path / "home"))
    login_bin, tree, lab = tmp_path / "home" / ".local" / "bin", tmp_path / "tree", tmp_path / "lab"
    for folder in (login_bin, tree, lab):
        folder.mkdir(parents=True)
    (login_bin / "agy").write_text(f"#!{sys.executable}\n{_FAKE_AGY}")
    (login_bin / "agy").chmod(0o755)
    python_bin = tmp_path / "bin"
    python_bin.mkdir()
    (python_bin / "python3").symlink_to(sys.executable)
    (lab / "task.md").write_text('Fix "the" bug.\n')
    record = tmp_path / "record.json"
    result = subprocess.run(
        ["sh", "-c", script],
        cwd=tree,
        env={
            "PATH": f"{python_bin}{os.pathsep}{os.defpath}",
            "HOME": str(tmp_path / "other-home"),
            ENV_HARNESS_DIR: str(lab / "harness"),
            "ASCENT_TASK": str(lab / "task.md"),
            "ASCENT_MODEL": "ignored-model",
            "FAKE_AGY_RECORD": str(record),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, (json.loads(record.read_text()) if record.exists() else {}), lab / "harness"


def test_the_harness_is_registered_and_reads_its_harness_folder() -> None:
    """Register agy with no pinned release, the plain parser and the harness folder launch."""
    assert HARNESS_ID == BLACKBOX_HARNESS_ANTIGRAVITY_CLI
    assert REGISTRY[HARNESS_ID] is SPEC
    assert (SPEC.binary, SPEC.version, SPEC.output_format) == ("agy", "", "plain")
    assert reads_harness_dir(SPEC)


def test_the_launch_holds_no_key_and_no_gateway() -> None:
    """Keep every key and the gateway out of the launch, because agy uses the mounted login."""
    launch = SPEC.launch("any-model", GatewayConfig(url="https://gw.example/v1", api_key="secret-key"))
    text = json.dumps({"run": launch.run_command, "env": launch.env, "files": launch.files})
    assert "secret-key" not in text
    assert "gw.example" not in text
    assert not any("KEY" in name or "TOKEN" in name for name in launch.env)
    assert json.loads(launch.files[SETTINGS_FILE])["permissions"] == {"allow": [], "ask": [], "deny": []}


def test_the_entry_runs_the_login_agy_with_the_prompt_on_stdin_and_prints_only_its_answer(tmp_path: Path) -> None:
    """Run agy from the login home, send the prompt as one stream-json event, and print the final response.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    result, seen, harness = _run_entry(tmp_path)

    assert result.returncode == 0, result.stderr
    assert seen["home"] == str(tmp_path / "home")
    assert json.loads(seen["stdin"]) == {"event": "user", "message": {"content": 'Fix "the" bug.\n'}}
    assert "--dangerously-skip-permissions" in seen["argv"]
    assert "Fix" not in " ".join(seen["argv"])
    assert parse_plain_output(result.stdout)[0] == "Patched the bug."
    assert (harness / INPUT_FILE).is_file()
    assert (harness / OUTPUT_FILE).is_file()
    assert sorted(path.name for path in (tmp_path / "tree").iterdir()) == []


def test_a_failed_turn_keeps_the_exit_status_and_shows_the_stream(tmp_path: Path) -> None:
    """Keep agy's exit status, and print its whole stream when it reports no result.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    result, _, _ = _run_entry(tmp_path, FAKE_AGY_FAIL="1")

    assert result.returncode == 3
    assert "agy: not signed in" in result.stdout


def test_a_protected_subscription_proposer_step_gets_no_gateway_key() -> None:
    """Give the proposer box no route key in its env or script, also when the run has a budget route."""
    calls: list[tuple[str, Mapping[str, str] | None]] = []

    def run_command(
        tree: str,
        command: str,
        grants: tuple[Grant, ...] = (),
        *,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
        login: bool = False,
    ) -> tuple[CommandResult, str]:
        """Record the step's script and env.

        Args:
            tree: The tree the step starts from.
            command: The step's script.
            grants: The box's grants.
            timeout_seconds: The step's time limit.
            env: The step's extra environment.
            login: Not used.

        Returns:
            A passed step and its tree.
        """
        calls.append((command, env))
        return CommandResult(0), "after"

    ctx: Any = SimpleNamespace(repo_seed=RepoSeed(tree_id="seed"), run_command=run_command, record_cli_call=None)
    options: Any = SimpleNamespace(
        model="any-model",
        proposer=BlackboxProposer(subscription_cli="antigravity"),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="https://gw.example/v1", api_key="route-key"),
        budget_route={"token": "route-key"},
        repo={"file_proposer": True},
    )
    proposer = loop_tools.FileProposer(ctx, options, ".lab")

    assert proposer.run("start") == ("after", None)
    [(script, env)] = calls
    assert "route-key" not in script
    assert ENV_API_KEY not in (env or {})
    assert "route-key" not in json.dumps(env)
