"""Tests for the Terminus 2 harness: gateway-only launch, pins, effort, protected mode and output parsing."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import litellm
import pytest

from core.api.model_catalog import REASONING_EFFORTS
from core.exceptions import ServiceError

from ..harness import GatewayConfig, build_launch, harness_entry
from ..harness_bridge import parse_output, parse_pi_output
from ..harnesses import REGISTRY
from ..harnesses.base import _version_check
from ..harnesses.terminus import ENV_REASONING_EFFORT, HARBOR_VERSION, HARNESS_ID, RUNNER_FILE, SPEC
from .mocks import FakeGateway

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="secret-key")
_DIRECT_KEYS = (
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
)
_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Synthetic stdout of one runner turn: uv noise around the single Pi-shaped
# event the runner prints. No real model, key or account produced it.
_RECORDED_STDOUT = "\n".join(
    [
        "Installed 112 packages in 1.2s",
        "not json at all",
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "The file is written."}],
                    "usage": {"input": 200, "output": 40},
                },
            }
        ),
        "",
    ]
)

# A fake ``harbor`` package with the four names the runner imports. The fake
# agent runs one command in the shell the runner gives it and records what it saw.
_FAKE_HARBOR = {
    "harbor/__init__.py": "",
    "harbor/agents/__init__.py": "",
    "harbor/environments/__init__.py": "",
    "harbor/models/__init__.py": "",
    "harbor/models/agent/__init__.py": "",
    "harbor/environments/base.py": """
class ExecResult:
    def __init__(self, stdout, stderr, return_code):
        self.stdout, self.stderr, self.return_code = stdout, stderr, return_code
""",
    "harbor/models/agent/context.py": """
class AgentContext:
    n_input_tokens = None
    n_output_tokens = None
""",
    "harbor/agents/terminus_2/tmux_session.py": """
class TmuxSession:
    started = None

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def start(self):
        TmuxSession.started = self.kwargs
""",
    "harbor/agents/terminus_2/__init__.py": """
import asyncio
import json
import os
from types import SimpleNamespace

from harbor.agents.terminus_2.tmux_session import TmuxSession


class Terminus2:
    def __init__(self, logs_dir, model_name, api_base, llm_kwargs, reasoning_effort, record_terminal_session):
        self.seen = {
            "logs_dir": str(logs_dir),
            "model_name": model_name,
            "api_base": api_base,
            "llm_kwargs": llm_kwargs,
            "reasoning_effort": reasoning_effort,
            "record_terminal_session": record_terminal_session,
        }
        self.options = SimpleNamespace(tmux_pane_width=160, tmux_pane_height=40, llm_kwargs=llm_kwargs)
        self._extra_env = {}
        self._chat = None

    @staticmethod
    def name():
        return "terminus-2"

    async def run(self, instruction, environment, context):
        if os.environ.get("FAKE_HARBOR_HANG"):
            open(os.environ["FAKE_HARBOR_HANG"], "w").close()
            await asyncio.sleep(3600)
        result = await environment.exec("echo hi > out.txt; env")
        shell_env = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        tmux = TmuxSession.started
        # Harbor 0.25.0 dumps ``options.llm_kwargs`` into this file after every turn.
        trajectory = os.path.join(self.seen["logs_dir"], "trajectory.json")
        with open(trajectory, "w") as handle:
            json.dump({"agent": {"extra": {"llm_kwargs": self.options.llm_kwargs}}}, handle)
        with open(trajectory) as handle:
            trajectory_text = handle.read()
        record = {
            **self.seen,
            "instruction": instruction,
            "exit": result.return_code,
            "shell_keys": sorted(k for k in ("ASCENT_MODEL_KEY",) if k in shell_env),
            "tmux_tmpdir_set": "TMUX_TMPDIR" in shell_env,
            "pane_log_in_logs_parent": str(tmux["logging_path"]).startswith(str(os.path.dirname(self.seen["logs_dir"]))),
            "asciinema": [tmux["local_asciinema_recording_path"], tmux["remote_asciinema_recording_path"]],
            "trajectory": trajectory_text,
        }
        with open(os.environ["FAKE_HARBOR_RECORD"], "w") as handle:
            json.dump(record, handle)
        context.n_input_tokens, context.n_output_tokens = 11, 7
        self._chat = SimpleNamespace(
            messages=[
                {"role": "user", "content": instruction},
                {"role": "assistant", "content": json.dumps({"analysis": "answer to " + instruction.strip()})},
            ]
        )
""",
}


def _fake_harbor(root: Path) -> Path:
    """Write the fake ``harbor`` package so the runner executes without the real one.

    Args:
        root: Directory to hold the fake package.

    Returns:
        The directory to put on ``PYTHONPATH``.
    """
    for name, content in _FAKE_HARBOR.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return root


def _start_runner(tmp_path: Path, launch_files: dict[str, str], *, tmux: bool = True, **env: str) -> subprocess.Popen:
    """Start the generated runner with the current Python against the fake Harbor package.

    The fake ``tmux`` appends its arguments to ``FAKE_TMUX_LOG`` when that is set.

    Args:
        tmp_path: Test directory; the workspace, harness folder and fake package live under it.
        launch_files: Generated launch files to write into the harness folder.
        tmux: Whether a fake ``tmux`` is on ``PATH``.
        **env: Extra environment variables.

    Returns:
        The running process.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if tmux:
        fake_tmux = bin_dir / "tmux"
        fake_tmux.write_text('#!/bin/sh\necho "$@" >> "${FAKE_TMUX_LOG:-/dev/null}"\n')
        fake_tmux.chmod(0o755)
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    harness_dir = tmp_path / "harness"
    for name, content in launch_files.items():
        path = harness_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return subprocess.Popen(
        [sys.executable, str(harness_dir / RUNNER_FILE)],
        cwd=workspace,
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
            "PYTHONPATH": str(_fake_harbor(tmp_path / "fake")),
            "APP_HARNESS_DIR": str(harness_dir),
            **env,
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _run_runner(
    tmp_path: Path, launch_files: dict[str, str], *, tmux: bool = True, **env: str
) -> subprocess.CompletedProcess:
    """Run the generated runner to the end against the fake Harbor package.

    Args:
        tmp_path: Test directory; the workspace, harness folder and fake package live under it.
        launch_files: Generated launch files to write into the harness folder.
        tmux: Whether a fake ``tmux`` is on ``PATH``.
        **env: Extra environment variables.

    Returns:
        The finished process.
    """
    proc = _start_runner(tmp_path, launch_files, tmux=tmux, **env)
    try:
        stdout, stderr = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def test_spec_is_registered_with_a_pinned_version_and_the_pi_parser() -> None:
    """The registry lists ``terminus`` with the exact Harbor pin, an offline probe and an existing parser."""
    assert REGISTRY[HARNESS_ID] is SPEC
    assert HARNESS_ID == "terminus"
    assert SPEC.version == HARBOR_VERSION == "0.25.0"
    assert SPEC.output_format == "pi"
    assert parse_output("pi", _RECORDED_STDOUT) == parse_pi_output(_RECORDED_STDOUT)
    assert "--offline" in SPEC.binary
    assert "--with harbor==0.25.0" in SPEC.binary


def test_launch_routes_through_the_gateway_with_blank_provider_keys_and_no_telemetry() -> None:
    """The env carries the gateway under the one model name set, blanks every direct key and turns telemetry off."""
    launch = SPEC.launch("gpt-x", _GATEWAY)

    assert launch.run_command == (
        'PATH="$HOME/.local/bin:$PATH" uv run --quiet --script "$APP_HARNESS_DIR/terminus/run_agent.py"'
    )
    assert launch.instructions_file == "AGENTS.md"
    assert launch.env["ASCENT_MODEL_KEY"] == _GATEWAY.api_key
    assert launch.env["ASCENT_MODEL"] == "gpt-x"
    for name in _DIRECT_KEYS:
        assert launch.env[name] == ""
    assert launch.env["HARBOR_TELEMETRY"] == "0"
    assert launch.env["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert launch.env["DO_NOT_TRACK"] == "1"
    assert ENV_REASONING_EFFORT not in launch.env
    assert launch.parse_output is parse_pi_output
    for content in launch.files.values():
        assert _GATEWAY.api_key not in content


def test_runner_pins_harbor_and_embeds_the_gateway_url() -> None:
    """The uv script header pins Harbor and its model client, and the URL is a literal in the script."""
    runner = SPEC.launch("m", _GATEWAY).files[RUNNER_FILE]

    for pin in ("harbor==0.25.0", "litellm==1.93.0", "openai==2.24.0"):
        assert f'#   "{pin}",' in runner
    assert '# requires-python = ">=3.12,<3.15"' in runner
    assert f"GATEWAY_URL = {_GATEWAY.url!r}" in runner
    compile(runner, RUNNER_FILE, "exec")


def test_install_checks_the_pin_then_installs_uv_and_warms_the_cache() -> None:
    """The install skips work when the pinned Harbor is warm and otherwise installs the exact uv pin."""
    install = SPEC.launch("m", _GATEWAY).install_command

    assert install is not None
    assert install.startswith(f'export PATH="$HOME/.local/bin:$PATH"; {_version_check(SPEC.binary, HARBOR_VERSION)} ||')
    assert "uv==0.13.11" in install
    assert "uv run --quiet --no-project" in install


@pytest.mark.parametrize("effort", _EFFORTS)
def test_every_supported_effort_passes_unchanged(effort: str) -> None:
    """Each Skynet effort reaches the runner as the same string, with no remap.

    Args:
        effort: A Skynet effort.
    """
    assert SPEC.launch("m", _GATEWAY, reasoning_effort=effort).env[ENV_REASONING_EFFORT] == effort


@pytest.mark.parametrize("effort", [None, ""])
def test_no_effort_is_left_to_the_model_default(effort: str | None) -> None:
    """Without an effort, the runner gets none and the model default applies.

    Args:
        effort: An empty effort.
    """
    assert ENV_REASONING_EFFORT not in SPEC.launch("m", _GATEWAY, reasoning_effort=effort).env


@pytest.mark.parametrize("effort", ["default", "HIGH", "turbo"])
def test_unsupported_effort_stops_the_launch(effort: str) -> None:
    """An effort Terminus 2 does not accept is refused, not dropped or remapped.

    Args:
        effort: An effort Terminus 2 does not accept.
    """
    with pytest.raises(ServiceError, match="reasoning effort"):
        SPEC.launch("m", _GATEWAY, reasoning_effort=effort)


def test_spec_declares_every_skynet_effort_for_the_submit_check() -> None:
    """Submit offers and accepts exactly the levels the launch passes unchanged (SKY-585)."""
    assert SPEC.supported_efforts == REASONING_EFFORTS


@pytest.mark.parametrize(
    "url",
    ["", "gw.example/v1", "ftp://gw.example", "https://user:pw@gw.example", "https://gw.example/v1'", "https://gw ex"],
)
def test_launch_refuses_a_bad_gateway_url(url: str) -> None:
    """Without a clean absolute http(s) URL there is no launch, so no direct provider route.

    Args:
        url: A gateway URL that is not a clean absolute http(s) URL.
    """
    with pytest.raises(ServiceError):
        SPEC.launch("m", GatewayConfig(url=url, api_key="secret-key"))


def test_runner_drives_terminus_through_the_gateway_and_prints_a_pi_event(tmp_path: Path) -> None:
    """Against a fake Harbor, the runner wires the gateway, keeps the token out of the shell and its files, and cleans up.

    Args:
        tmp_path: Test directory; the workspace and fake package live under it.
    """
    launch = SPEC.launch("gpt-x", _GATEWAY, reasoning_effort="xhigh")
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Write out.txt.\n")
    record = tmp_path / "record.json"
    env = dict(launch.env)
    env.update(ASCENT_TASK=str(prompt), FAKE_HARBOR_RECORD=str(record), TMPDIR=str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()

    result = _run_runner(tmp_path, launch.files, **env)

    assert result.returncode == 0, result.stderr
    seen = json.loads(record.read_text())
    assert seen == {
        "logs_dir": seen["logs_dir"],
        "model_name": "openai/gpt-x",
        "api_base": _GATEWAY.url,
        "llm_kwargs": {"api_key": _GATEWAY.api_key, "extra_body": {"reasoning_effort": "xhigh"}},
        "reasoning_effort": None,
        "record_terminal_session": False,
        "instruction": "Write out.txt.\n",
        "exit": 0,
        "shell_keys": [],
        "tmux_tmpdir_set": True,
        "pane_log_in_logs_parent": True,
        "asciinema": [None, None],
        "trajectory": seen["trajectory"],
    }
    assert _GATEWAY.api_key not in seen["trajectory"]
    assert json.loads(seen["trajectory"])["agent"]["extra"]["llm_kwargs"] == {
        "extra_body": {"reasoning_effort": "xhigh"}
    }
    assert seen["logs_dir"].startswith(str(tmp_path / "tmp"))
    assert list((tmp_path / "tmp").iterdir()) == []
    assert (tmp_path / "ws" / "out.txt").read_text() == "hi\n"
    assert parse_pi_output(result.stdout) == ("answer to Write out.txt.", {"input_tokens": 11, "output_tokens": 7})


def test_runner_without_an_effort_sends_no_effort(tmp_path: Path) -> None:
    """Without an effort, the runner adds no ``extra_body`` and the model default applies.

    Args:
        tmp_path: Test directory; the workspace and fake package live under it.
    """
    launch = SPEC.launch("gpt-x", _GATEWAY)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Fix it.\n")
    record = tmp_path / "record.json"
    env = {**launch.env, "ASCENT_TASK": str(prompt), "FAKE_HARBOR_RECORD": str(record)}

    result = _run_runner(tmp_path, launch.files, **env)

    assert result.returncode == 0, result.stderr
    seen = json.loads(record.read_text())
    assert (seen["llm_kwargs"], seen["reasoning_effort"]) == ({"api_key": _GATEWAY.api_key}, None)


@pytest.mark.parametrize("model", ["openai/gpt-5.5", "openai/gpt-5.2", "openai/o3", "openai/gateway-model"])
@pytest.mark.parametrize("effort", _EFFORTS)
def test_litellm_sends_the_extra_body_effort_unchanged_with_drop_params(model: str, effort: str) -> None:
    """LiteLLM puts the ``extra_body`` effort in the request as is, even for a gpt-5 id with ``drop_params``.

    This uses the backend's LiteLLM, not the box's 1.93.0 pin. A check with the
    pinned Harbor and LiteLLM is in the PR body.

    Args:
        model: A LiteLLM model id on the ``openai/`` route.
        effort: A Skynet effort level.
    """
    with FakeGateway(reply="ok") as gateway:
        litellm.completion(
            model=model,
            messages=[{"role": "user", "content": "hi"}],
            api_base=gateway.url,
            api_key="k",
            drop_params=True,
            extra_body={"reasoning_effort": effort},
        )

    assert gateway.requests[-1]["body"]["reasoning_effort"] == effort


def test_sigterm_kills_tmux_and_removes_the_temp_folder(tmp_path: Path) -> None:
    """A budget stop sends SIGTERM; the runner still kills tmux and removes its temp folder.

    Args:
        tmp_path: Test directory; the workspace and fake package live under it.
    """
    launch = SPEC.launch("m", _GATEWAY)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Fix it.\n")
    ready = tmp_path / "ready"
    tmux_log = tmp_path / "tmux.log"
    (tmp_path / "tmp").mkdir()
    env = {
        **launch.env,
        "ASCENT_TASK": str(prompt),
        "FAKE_HARBOR_HANG": str(ready),
        "FAKE_TMUX_LOG": str(tmux_log),
        "TMPDIR": str(tmp_path / "tmp"),
    }
    proc = _start_runner(tmp_path, launch.files, **env)
    deadline = time.monotonic() + 20
    try:
        while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if not ready.exists():
            proc.kill()
            pytest.fail(proc.communicate(timeout=5)[1])
        proc.send_signal(signal.SIGTERM)
        _, stderr = proc.communicate(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    assert proc.returncode == 128 + signal.SIGTERM, stderr
    assert "kill-server" in tmux_log.read_text()
    assert list((tmp_path / "tmp").iterdir()) == []


def test_runner_refuses_without_the_gateway_token(tmp_path: Path) -> None:
    """The runner exits before any agent call when the gateway token is missing.

    Args:
        tmp_path: Test directory; the workspace and fake package live under it.
    """
    launch = SPEC.launch("m", _GATEWAY)
    record = tmp_path / "record.json"
    env = {**launch.env, "ASCENT_MODEL_KEY": "", "FAKE_HARBOR_RECORD": str(record)}

    result = _run_runner(tmp_path, launch.files, **env)

    assert result.returncode != 0
    assert "gateway" in result.stderr
    assert not record.exists()


def test_runner_stops_when_tmux_is_missing(tmp_path: Path) -> None:
    """Without tmux the runner exits with a clear message instead of Harbor's root package install.

    Args:
        tmp_path: Test directory; the workspace and fake package live under it.
    """
    launch = SPEC.launch("m", _GATEWAY)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Fix it.\n")
    record = tmp_path / "record.json"
    env = {**launch.env, "ASCENT_TASK": str(prompt), "FAKE_HARBOR_RECORD": str(record)}

    result = _run_runner(tmp_path, launch.files, tmux=False, **env)

    assert result.returncode != 0
    assert "needs tmux" in result.stderr
    assert not record.exists()


def test_recorded_output_sample_parses_to_the_answer_and_usage() -> None:
    """A recorded runner stdout turns into the final answer and token usage."""
    assert parse_pi_output(_RECORDED_STDOUT) == ("The file is written.", {"input_tokens": 200, "output_tokens": 40})


# The box's own model proxy URL and key. The proposer step sets them, and the harness entry must use them
# in place of the gateway URL and key that the launch got (SKY-1090).
_BOX_URL = "http://127.0.0.1:9/box"
_BOX_KEY = "box-key"


def _run_entry(tmp_path: Path, effort: str | None) -> tuple[str, dict[str, str]]:
    """Run the harness entry with the install left out and an env dump in place of the agent.

    Args:
        tmp_path: Test directory; the repository root and the harness folder live under it.
        effort: The run's reasoning effort, or ``None``.

    Returns:
        The entry script and the environment that the agent command gets.
    """
    launch = build_launch(SPEC, "m", _GATEWAY, effort)
    script = harness_entry(SPEC, "m", _GATEWAY, effort)
    install = f"{{ {launch.install_command}; }} || exit $?\n"
    assert install in script
    assert script.endswith(f" && {launch.run_command}\n")
    dump = tmp_path / "env.json"
    dry = script.replace(install, "").removesuffix(f"{launch.run_command}\n") + (
        f"python3 -c 'import json,os; print(json.dumps(dict(os.environ)))' > {shlex.quote(str(dump))}\n"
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
    return script, json.loads(dump.read_text())


def test_harness_entry_writes_the_runner_under_the_harness_folder(tmp_path: Path) -> None:
    """The entry installs Harbor online, puts the runner with the box URL in the harness folder and maps the effort.

    Args:
        tmp_path: Test directory; the repository root and the harness folder live under it.
    """
    script, env = _run_entry(tmp_path, "high")

    assert _GATEWAY.api_key not in script
    assert _GATEWAY.url not in env.values()
    assert env["ASCENT_MODEL_URL"] == _BOX_URL
    assert env["ASCENT_MODEL_KEY"] == _BOX_KEY
    assert list((tmp_path / "repo").iterdir()) == []
    runner = (tmp_path / "harness" / RUNNER_FILE).read_text()
    assert f"GATEWAY_URL = {_BOX_URL!r}" in runner
    assert '--script "$APP_HARNESS_DIR/terminus/run_agent.py"' in script
    assert "env -u UV_OFFLINE uv run --quiet --no-project" in script
    assert env[ENV_REASONING_EFFORT] == "high"
    assert env["UV_OFFLINE"] == "1"
    with pytest.raises(ServiceError, match="ultra"):
        harness_entry(SPEC, "m", _GATEWAY, "ultra")
