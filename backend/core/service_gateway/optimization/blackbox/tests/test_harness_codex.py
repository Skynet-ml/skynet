"""Tests for the Codex harness: the launch, its config and the effort levels."""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from core.exceptions import ServiceError

from ..harness import GatewayConfig, harness_entry
from ..harnesses import REGISTRY
from ..harnesses.base import ENV_HARNESS_DIR
from ..harnesses.codex import CODEX_EFFORTS, CODEX_VERSION, SPEC

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")
_CONFIG = ".app/codex/config.toml"
# A stand-in ``codex`` binary: it records its home, the files there, its arguments, its model key and the config it
# finds, and calls no model.
_FAKE_CODEX = f"""#!/bin/sh
[ "$1" = --version ] && {{ echo "codex-cli {CODEX_VERSION}"; exit 0; }}
printf '%s\\n' "$CODEX_HOME" > "$RECORD/home"
printf '%s\\n' "$@" > "$RECORD/args"
printf '%s\\n' "$ASCENT_MODEL_KEY" > "$RECORD/key"
ls -A "$CODEX_HOME" > "$RECORD/home_files"
cp "$CODEX_HOME/config.toml" "$RECORD/config.toml"
printf '%s\\n' '{{"type":"item.completed","item":{{"type":"agent_message","text":"done"}}}}'
"""


def _box(tmp_path: Path) -> dict[str, str]:
    """Make a box-like workspace, task file and stand-in ``codex`` binary, and return the step env.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The env a proposer step gives its entry, with ``PATH`` led by the stand-in binary.
    """
    workspace, record, bin_dir = (tmp_path / name for name in ("repo", "record", "bin"))
    for folder in (workspace, record, bin_dir):
        folder.mkdir()
    (workspace / "TASK.md").write_text("Make the tests pass.")
    fake = bin_dir / "codex"
    fake.write_text(_FAKE_CODEX)
    fake.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        ENV_HARNESS_DIR: str(tmp_path / "harness"),
        "ASCENT_TASK": str(workspace / "TASK.md"),
        "RECORD": str(record),
    }


@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
def test_supported_effort_passes_to_codex_unchanged(effort: str) -> None:
    """Write each supported level into the Codex config as the user picked it.

    Args:
        effort: The user's effort level.
    """
    config = tomllib.loads(SPEC.launch("m", _GATEWAY, reasoning_effort=effort).files[_CONFIG])
    assert config["model_reasoning_effort"] == effort


@pytest.mark.parametrize("effort", ["ultra", "persistent", "auto", "turbo", "HIGH", " high"])
def test_unsupported_effort_is_refused(effort: str) -> None:
    """Refuse a level Codex does not send unchanged, so no run gets an effort the user did not pick.

    Args:
        effort: An effort level outside :data:`CODEX_EFFORTS`.
    """
    with pytest.raises(ServiceError, match="does not support the effort level"):
        SPEC.launch("m", _GATEWAY, reasoning_effort=effort)


@pytest.mark.parametrize("effort", [None, ""])
def test_no_effort_keeps_the_codex_default(effort: str | None) -> None:
    """Leave the effort out of the config, so Codex keeps its own default.

    Args:
        effort: No effort level.
    """
    config = tomllib.loads(SPEC.launch("m", _GATEWAY, reasoning_effort=effort).files[_CONFIG])
    assert "model_reasoning_effort" not in config


def test_spec_declares_the_codex_efforts_for_the_submit_check() -> None:
    """Declare the levels on the spec, so submit refuses any other level before paid work."""
    assert REGISTRY["codex"].supported_efforts == CODEX_EFFORTS
    assert CODEX_EFFORTS == ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def test_codex_lists_each_proposer_mcp_server_at_the_gateway_relay_path() -> None:
    """Give each [proposer] server only a gateway relay url: no real url, header or key (SKY-610).

    Each server is required, so ``codex exec`` fails when it does not start (SKY-618).
    """
    config = tomllib.loads(SPEC.launch("m", _GATEWAY, mcp_servers=("search", "my tools")).files[_CONFIG])

    assert config["mcp_servers"] == {
        "search": {"url": "https://gw.example/v1/mcp/search", "required": True, "startup_timeout_sec": 60},
        "my tools": {"url": "https://gw.example/v1/mcp/my%20tools", "required": True, "startup_timeout_sec": 60},
    }


def test_codex_without_proposer_mcp_servers_lists_none() -> None:
    """Leave MCP out of the config when the proposer's file lists no server."""
    assert "mcp_servers" not in tomllib.loads(SPEC.launch("m", _GATEWAY).files[_CONFIG])


def test_codex_config_is_relative_to_the_harness_folder_not_the_tree() -> None:
    """Key the only config file under the harness folder, so no Codex state enters a version (SKY-1098)."""
    launch = SPEC.launch("m", _GATEWAY)

    assert list(launch.files) == [_CONFIG]
    assert f'CODEX_HOME="${ENV_HARNESS_DIR}/.app/codex" codex exec' in launch.run_command


def test_codex_config_sends_model_calls_to_the_gateway_responses_api() -> None:
    """Point Codex at the gateway's Responses API with the key from the environment, never in the file."""
    launch = SPEC.launch("openai/gpt-5", _GATEWAY)
    config = tomllib.loads(launch.files[_CONFIG])
    provider = config["model_providers"][config["model_provider"]]

    assert config["model"] == "openai/gpt-5"
    assert provider["base_url"] == "https://gw.example/v1"
    assert provider["wire_api"] == "responses"
    assert provider["env_key"] == "ASCENT_MODEL_KEY"
    assert launch.env["ASCENT_MODEL_KEY"] == "secret-key"
    assert "secret-key" not in launch.files[_CONFIG]
    # The gateway prices only caller-run tools, so provider-run tools stay off.
    assert config["web_search"] == "disabled"
    assert config["features"]["multi_agent"] is False


@pytest.mark.parametrize("guarded", [False, True], ids=["open", "guarded"])
def test_codex_run_command_reads_its_home_from_the_harness_folder(tmp_path: Path, guarded: bool) -> None:
    """Run the launch with a stand-in binary: Codex gets the harness folder's config and the task text.

    With the guard set, the refusal hook lands next to the config and Codex gets the hook trust flag, so the
    hook runs; without it, Codex gets neither.

    Args:
        tmp_path: Pytest's temporary folder.
        guarded: Whether the step sets ``APP_GUARD_CODEX``.
    """
    launch = SPEC.launch("m", _GATEWAY, reasoning_effort="high")
    env = _box(tmp_path)
    if guarded:
        guard = tmp_path / "guard-hooks.json"
        guard.write_text("{}")
        env["APP_GUARD_CODEX"] = str(guard)
    harness_dir, workspace, record = (tmp_path / name for name in ("harness", "repo", "record"))
    for name, text in launch.files.items():
        (harness_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (harness_dir / name).write_text(text)

    result = subprocess.run(
        ["bash", "-c", launch.run_command], cwd=workspace, env=env, capture_output=True, text=True, check=True
    )

    assert (record / "home").read_text().strip() == str(harness_dir / ".app" / "codex")
    assert tomllib.loads((record / "config.toml").read_text())["model_reasoning_effort"] == "high"
    args = (record / "args").read_text().splitlines()
    assert args[-1] == "Make the tests pass."
    assert {"exec", "--json", "--skip-git-repo-check"} <= set(args)
    assert ("--dangerously-bypass-hook-trust" in args) is guarded
    home_files = sorted((record / "home_files").read_text().split())
    assert home_files == (["config.toml", "hooks.json"] if guarded else ["config.toml"])
    assert sorted(path.name for path in workspace.iterdir()) == ["TASK.md"]
    assert launch.parse_output(result.stdout)[0] == "done"


def test_codex_harness_entry_writes_the_box_url_into_the_config_at_run_time(tmp_path: Path) -> None:
    """Run the step entry: the config names the box's model proxy, and Codex gets the key only from the env.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    script = harness_entry(SPEC, "openai/gpt-5", _GATEWAY, "low")
    env = _box(tmp_path) | {
        "ASCENT_MODEL_URL": "http://127.0.0.1:9/v1",
        "ASCENT_MODEL_KEY": "box-key",
        "ASCENT_MODEL": "openai/gpt-5",
    }

    subprocess.run(["bash", "-c", script], cwd=tmp_path / "repo", env=env, capture_output=True, text=True, check=True)

    assert (tmp_path / "record" / "key").read_text().strip() == "box-key"
    config = tomllib.loads((tmp_path / "record" / "config.toml").read_text())
    assert config["model_providers"]["app"]["base_url"] == "http://127.0.0.1:9/v1"
    assert config["model_reasoning_effort"] == "low"
    assert (tmp_path / "record" / "home").read_text().strip() == str(tmp_path / "harness" / ".app" / "codex")
    assert sorted(path.name for path in (tmp_path / "repo").iterdir()) == ["TASK.md"]
    assert "box-key" not in (tmp_path / "harness" / _CONFIG).read_text()


def test_codex_sends_no_hidden_retries_to_the_metered_gateway() -> None:
    """Keep Codex request and stream retries at 0: the gateway meters each attempt (SKY-1170)."""
    provider = tomllib.loads(SPEC.launch("m", _GATEWAY).files[_CONFIG])["model_providers"]["app"]

    assert (provider["request_max_retries"], provider["stream_max_retries"]) == (0, 0)
