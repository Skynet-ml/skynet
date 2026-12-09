"""Tests for the Kimi Code harness: registry entry, gateway-only launch, effort names and output parsing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.models.blackbox import BLACKBOX_HARNESS_KIMI_CODE

from ..harness import GatewayConfig, harness_entry, reads_harness_dir
from ..harness_bridge import parse_pi_output, tool_call_ids
from ..harnesses import REGISTRY
from ..harnesses.base import ENV_HARNESS_DIR
from ..harnesses.kimi_code import (
    KIMI_CODE_BASE_URL_FILE,
    KIMI_CODE_TO_PI,
)

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="parent-secret-key")
_BOX_URL = "http://127.0.0.1:9/box/v1"
_BOX_KEY = "box-proxy-key"
# A fake ``kimi`` 2.5.3: it records what the run gave it, edits one tree file
# and writes the main agent journal that :data:`KIMI_CODE_TO_PI` reads.
_FAKE_KIMI = r"""import json, os, pathlib, sys
if sys.argv[1:] == ["--version"]:
    print("2.5.3")
    sys.exit(0)
home = pathlib.Path(os.environ["KIMI_CODE_HOME"])
seen = {name: os.environ.get(name) for name in ("KIMI_MODEL_BASE_URL", "KIMI_MODEL_API_KEY", "KIMI_MODEL_NAME")}
seen["argv"] = sys.argv[1:]
seen["config"] = (home / "config.toml").read_text()
pathlib.Path(os.environ["FAKE_RECORD"]).write_text(json.dumps(seen))
pathlib.Path("app.py").write_text("print('fixed')\n")
journal = home / "sessions" / "ws" / "s" / "agents" / "main" / "wire.jsonl"
journal.parent.mkdir(parents=True)
part = {"type": "content.part", "stepUuid": "s1", "part": {"type": "text", "text": "Fixed app.py."}}
journal.write_text(json.dumps({"type": "context.append_loop_event", "event": part}) + "\n")
"""


def _loop_event(event: dict[str, object]) -> dict[str, object]:
    """Wrap a loop event as a Kimi Code 2.5.3 ``wire.jsonl`` record.

    Args:
        event: The loop event.

    Returns:
        The journal record.
    """
    return {"type": "context.append_loop_event", "agentId": "main", "event": event}


def _text(step: str, text: str) -> dict[str, object]:
    """Build a journal record for one text part of a model step.

    Args:
        step: The step uuid.
        text: The text.

    Returns:
        The journal record.
    """
    return _loop_event({"type": "content.part", "stepUuid": step, "part": {"type": "text", "text": text}})


def _parse_main_journal(tmp_path: Path, records: list[dict[str, object]]) -> str | None:
    """Write a main agent journal and return the answer :data:`KIMI_CODE_TO_PI` reads from it.

    Args:
        tmp_path: Test folder.
        records: The journal records.

    Returns:
        The answer the Pi parser reads.
    """
    sessions = tmp_path / "sessions"
    journal = sessions / "ws1" / "sess1" / "agents" / "main" / "wire.jsonl"
    journal.parent.mkdir(parents=True)
    journal.write_text("".join(json.dumps(record) + "\n" for record in records))
    result = subprocess.run(
        ["python3", "-I", "-c", KIMI_CODE_TO_PI, str(sessions)],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return parse_pi_output(result.stdout)[0]


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        ([_text("s2", "  One. "), _text("s2", "Two.  ")], "One. Two."),
        (
            [_loop_event({"type": "content.part", "stepUuid": "s2", "part": {"type": "think", "think": "x"}})],
            "Earlier.",
        ),
        ([_loop_event({"type": "tool.call", "stepUuid": "s2", "toolCallId": "c1", "name": "Read"})], "Earlier."),
        ([_text("s2", "   ")], "Earlier."),
    ],
)
def test_answer_is_the_text_of_the_last_model_step_with_text(
    tmp_path: Path, last: list[dict[str, object]], expected: str
) -> None:
    """Join the text parts of the last model step that has text, and keep an earlier answer otherwise."""
    assert _parse_main_journal(tmp_path, [_text("s1", "Earlier."), *last]) == expected


def test_hook_results_never_replace_the_answer(tmp_path: Path) -> None:
    """Read the answer only from model step text, so a hook result message after it never replaces it."""
    hook = {
        "type": "context.append_message",
        "agentId": "main",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "Stop hook\n\nAll checks passed."}],
            "origin": {"kind": "hook_result", "event": "Stop", "blocked": True},
        },
    }

    assert _parse_main_journal(tmp_path, [_text("s1", "The answer."), hook]) == "The answer."


def test_tool_calls_count_every_agent_like_the_token_usage(tmp_path: Path) -> None:
    """Count the tool calls of every agent journal, once each, and keep a call id that two agents share."""
    sessions = tmp_path / "sessions"
    agents = sessions / "ws1" / "sess1" / "agents"
    call = {"type": "tool.call", "stepUuid": "s1", "toolCallId": "call_1", "name": "Read"}
    for agent, records in {
        "main": [_loop_event(call), _loop_event(call), _text("s1", "Done.")],
        "sub1": [{"type": "context.append_loop_event", "agentId": "sub1", "event": call}],
    }.items():
        (agents / agent).mkdir(parents=True)
        (agents / agent / "wire.jsonl").write_text("".join(json.dumps(record) + "\n" for record in records))
    result = subprocess.run(
        ["python3", "-I", "-c", KIMI_CODE_TO_PI, str(sessions)],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )

    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert parse_pi_output(result.stdout)[0] == "Done."
    assert len({call for event in events for call in tool_call_ids("pi", event)}) == 2


def test_no_journal_gives_no_answer(tmp_path: Path) -> None:
    """Print an empty answer with zero usage when Kimi Code wrote no journal."""
    result = subprocess.run(
        ["python3", "-I", "-c", KIMI_CODE_TO_PI, str(tmp_path / "sessions")],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )

    assert parse_pi_output(result.stdout) == (None, {"input_tokens": 0, "output_tokens": 0})


def test_launch_reads_the_harness_folder_so_it_can_run_as_a_harness_step() -> None:
    """Kimi Code reads its launch files from ``$APP_HARNESS_DIR``, so staging and the harness step accept it."""
    assert reads_harness_dir(REGISTRY[BLACKBOX_HARNESS_KIMI_CODE])


def test_harness_entry_runs_kimi_code_in_the_tree_with_its_config_outside(tmp_path: Path) -> None:
    """Run the ``harness_entry`` script with a fake ``kimi``: box URL and key, effort, tree edit, no config in the tree.

    Args:
        tmp_path: Test folder; it holds the fake binaries, the tree and the lab folder.
    """
    script = harness_entry(REGISTRY[BLACKBOX_HARNESS_KIMI_CODE], "kimi-k2", _GATEWAY, "high")
    fake_bin, tree, lab = tmp_path / "bin", tmp_path / "tree", tmp_path / "lab"
    for folder in (fake_bin, tree, lab, tmp_path / "home"):
        folder.mkdir()
    (fake_bin / "kimi").write_text(f"#!{sys.executable}\n{_FAKE_KIMI}")
    (fake_bin / "curl").write_text("#!/bin/sh\nexit 1\n")
    for name in ("kimi", "curl"):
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
            "ASCENT_MODEL": "kimi-k2",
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
    assert seen["KIMI_MODEL_BASE_URL"] == _BOX_URL
    assert seen["KIMI_MODEL_API_KEY"] == _BOX_KEY
    assert seen["KIMI_MODEL_NAME"] == "kimi-k2"
    assert seen["argv"] == ["--prompt=Fix app.py.\n", "--output-format", "stream-json"]
    assert seen["config"] == '[thinking]\neffort = "high"\n'
    assert parse_pi_output(result.stdout)[0] == "Fixed app.py."
    assert sorted(path.name for path in tree.iterdir()) == ["app.py"]
    assert (tree / "app.py").read_text() == "print('fixed')\n"
    assert (lab / "harness" / KIMI_CODE_BASE_URL_FILE).read_text() == _BOX_URL
