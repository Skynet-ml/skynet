"""Tests for the Codex harness: the launch, its config, the effort levels and the subscription mode."""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from core.exceptions import ServiceError
from core.local import cli_login_folders

from ..harness import GatewayConfig, build_launch, harness_entry
from ..harnesses import REGISTRY
from ..harnesses.base import ENV_HARNESS_DIR
from ..harnesses.codex import CODEX_EFFORTS, CODEX_LOGIN_BIN_DIR, CODEX_LOGIN_HOME, CODEX_VERSION, GUEST_HOME, SPEC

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


# A stand-in ``codex`` for the subscription mode: it records its home, its arguments and the names of the
# credential variables it can see, and calls no model.
_FAKE_SUBSCRIPTION_CODEX = """#!/bin/sh
printf '%s\\n' "$CODEX_HOME" > "$RECORD/home"
printf '%s\\n' "$@" > "$RECORD/args"
env | cut -d= -f1 | grep -E 'KEY|TOKEN' > "$RECORD/secret_names"
ls -A "$CODEX_HOME" > "$RECORD/home_files"
printf '%s\\n' '{"type":"item.completed","item":{"type":"agent_message","text":"done"}}'
"""


def _subscription_box(tmp_path: Path) -> tuple[str, dict[str, str], Path]:
    """Make a box with a stand-in login folder and its ``codex``, and return the run command, env and login home.

    The command names the fixed guest home, so the test points it at a temporary login folder instead. The
    box's own ``codex`` is the routed stand-in, so a run that does not use the login copy's binary fails.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The subscription run command, the step env and the stand-in guest home.
    """
    env = _box(tmp_path)
    home = tmp_path / "guest"
    for folder in (home / ".codex", home / ".local" / "bin"):
        folder.mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text("{}")
    fake = home / ".local" / "bin" / "codex"
    fake.write_text(_FAKE_SUBSCRIPTION_CODEX)
    fake.chmod(0o755)
    launch = SPEC.launch("openrouter/openai/gpt-5", _GATEWAY, reasoning_effort="high", subscription=True)
    command = f"{launch.install_command} && {launch.run_command}"
    return command.replace(GUEST_HOME, str(home)), env, home


def test_subscription_launch_uses_the_login_copy_codex_and_installs_nothing(tmp_path: Path) -> None:
    """Fail with a sign-in hint when the login copy has no ``codex``, and never install one from npm.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    launch = SPEC.launch("gpt-5-codex", _GATEWAY, subscription=True)
    assert "npm" not in (launch.install_command or "")
    command, env, home = _subscription_box(tmp_path)
    (home / ".local" / "bin" / "codex").unlink()

    result = subprocess.run(
        ["bash", "-c", command], cwd=tmp_path / "repo", env=env, capture_output=True, text=True, check=False
    )

    assert result.returncode == 1
    assert "Sign in to Codex in the Mac app" in result.stderr
    assert not (tmp_path / "record" / "args").exists()


def test_subscription_guest_home_matches_the_login_folder_mount() -> None:
    """Keep the harness copy of the guest home equal to the folder that the login-folder copy mounts on."""
    assert GUEST_HOME == cli_login_folders.GUEST_HOME
    assert f"{cli_login_folders.GUEST_HOME}/.codex" == CODEX_LOGIN_HOME


def test_subscription_launch_holds_no_gateway_key_and_no_provider() -> None:
    """Give the ChatGPT-login launch no gateway key, no OpenAI key, no provider file and no gateway URL."""
    launch = SPEC.launch("gpt-5-codex", _GATEWAY, subscription=True)

    assert launch.files == {}
    assert not {"ASCENT_MODEL_KEY", "ASCENT_MODEL_URL", "OPENAI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"} & set(launch.env)
    assert "secret-key" not in repr(launch)
    assert "gw.example" not in repr(launch)
    assert f"CODEX_HOME={CODEX_LOGIN_HOME} " in launch.run_command
    assert f"{CODEX_LOGIN_BIN_DIR}/codex exec" in launch.run_command
    assert 'forced_login_method="chatgpt"' in launch.run_command


def test_subscription_entry_script_has_no_gateway_key() -> None:
    """Keep the gateway key out of the step script of a subscription launch, as for every harness."""
    launch = SPEC.launch("gpt-5-codex", _GATEWAY, subscription=True)

    assert "secret-key" not in launch.run_command
    assert "secret-key" not in (launch.install_command or "")


def test_build_launch_uses_the_subscription_for_a_codex_subscription_proposer() -> None:
    """Build the ChatGPT-login launch when the proposer names the codex subscription, and the routed one otherwise."""
    subscription = build_launch(SPEC, "gpt-5-codex", _GATEWAY, "low", "codex")
    routed = build_launch(SPEC, "gpt-5-codex", _GATEWAY, "low")

    assert f"{CODEX_LOGIN_BIN_DIR}/codex exec" in subscription.run_command
    assert "ASCENT_MODEL_KEY" not in subscription.env
    assert f"CODEX_HOME={CODEX_LOGIN_HOME}" not in routed.run_command


def test_subscription_entry_never_reads_the_gateway_key() -> None:
    """Keep the codex subscription step from exporting or reading ``ASCENT_MODEL_KEY`` (SKY-1218)."""
    script = harness_entry(SPEC, "gpt-5-codex", _GATEWAY, None, "codex")

    assert "secret-key" not in script
    assert "ASCENT_MODEL_KEY" not in script
    assert "OPENAI_API_KEY=" not in script


def test_build_launch_refuses_the_codex_subscription_on_another_harness() -> None:
    """Refuse the codex subscription for a harness that cannot use the ChatGPT login."""
    with pytest.raises(ValueError, match="needs the codex harness, not pi"):
        build_launch(REGISTRY["pi"], "m", _GATEWAY, None, "codex")


@pytest.mark.parametrize("guarded", [False, True], ids=["open", "guarded"])
def test_subscription_run_uses_the_login_folder_home(tmp_path: Path, guarded: bool) -> None:
    """Run Codex with its home on the login folder, the settings as ``-c`` overrides, and no credential env.

    The run's routed model id never reaches Codex, so the ChatGPT plan uses its own default model.

    With the guard set, the refusal hook lands in the login-folder copy and Codex gets the hook trust flag.

    Args:
        tmp_path: Pytest's temporary folder.
        guarded: Whether the step sets ``APP_GUARD_CODEX``.
    """
    command, env, home = _subscription_box(tmp_path)
    if guarded:
        guard = tmp_path / "guard-hooks.json"
        guard.write_text("{}")
        env["APP_GUARD_CODEX"] = str(guard)
    record = tmp_path / "record"

    result = subprocess.run(
        ["bash", "-c", command], cwd=tmp_path / "repo", env=env, capture_output=True, text=True, check=True
    )

    assert SPEC.launch("m", _GATEWAY, subscription=True).parse_output(result.stdout)[0] == "done"
    assert (record / "home").read_text().strip() == str(home / ".codex")
    args = (record / "args").read_text().splitlines()
    assert args[-1] == "Make the tests pass."
    assert not any(arg.startswith("model=") or "gpt-5" in arg for arg in args)
    for override in (
        'forced_login_method="chatgpt"',
        'web_search="disabled"',
        "features.multi_agent=false",
        'model_reasoning_effort="high"',
    ):
        assert args[args.index(override) - 1] == "-c"
    assert ("--dangerously-bypass-hook-trust" in args) is guarded
    assert (record / "secret_names").read_text().split() == []
    home_files = sorted((record / "home_files").read_text().split())
    assert home_files == (["auth.json", "hooks.json"] if guarded else ["auth.json"])
    assert sorted(path.name for path in (tmp_path / "repo").iterdir()) == ["TASK.md"]


def test_subscription_run_stops_when_the_guard_hook_cannot_be_copied(tmp_path: Path) -> None:
    """Stop before Codex starts when the refusal hook cannot reach the login folder.

    Args:
        tmp_path: Pytest's temporary folder.
    """
    command, env, _ = _subscription_box(tmp_path)
    env["APP_GUARD_CODEX"] = str(tmp_path / "missing-hooks.json")

    result = subprocess.run(
        ["bash", "-c", command], cwd=tmp_path / "repo", env=env, capture_output=True, text=True, check=False
    )

    assert result.returncode != 0
    assert not (tmp_path / "record" / "args").exists()


def test_subscription_refuses_proposer_mcp_servers() -> None:
    """Refuse [proposer] MCP servers: their relay is a gateway path, and this mode has no gateway."""
    with pytest.raises(ServiceError, match="mcp servers with a ChatGPT subscription"):
        SPEC.launch("gpt-5-codex", _GATEWAY, mcp_servers=("docs",), subscription=True)


def test_subscription_refuses_an_unsupported_effort() -> None:
    """Check the effort level in the subscription mode too."""
    with pytest.raises(ServiceError, match="does not support the effort level"):
        SPEC.launch("gpt-5-codex", _GATEWAY, reasoning_effort="ultra", subscription=True)
