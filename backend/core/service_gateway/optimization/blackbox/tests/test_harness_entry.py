"""Tests for ``harness_entry``: one registered harness as the shell entry of one proposer step (SKY-1090)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.service_gateway.optimization.blackbox.harness import GatewayConfig, build_launch, harness_entry
from core.service_gateway.optimization.blackbox.harnesses import REGISTRY, HarnessSpec
from core.service_gateway.optimization.blackbox.harnesses.base import HarnessLaunch

_KEY = "sk-secret-key"
_URL = "https://gw.example/v1"
_GATEWAY = GatewayConfig(url=_URL, api_key=_KEY)


def _spec(
    *,
    files: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
    install: str | None = None,
    run_command: str = "true",
    protected_env: dict[str, str] | None = None,
    output_format: str = "raw",
) -> HarnessSpec:
    """Build a fake harness whose launch gives fixed parts.

    Args:
        files: The launch files.
        env: The launch env.
        install: The install command.
        run_command: The run command.
        protected_env: The env added on top for a protected run.
        output_format: The harness output format.

    Returns:
        The spec.
    """

    def launch(model: str, gateway: GatewayConfig, reasoning_effort: str | None = None) -> HarnessLaunch:
        """Return the fixed launch.

        Args:
            model: The model id.
            gateway: The gateway.
            reasoning_effort: The effort.

        Returns:
            The launch.
        """
        del gateway
        return HarnessLaunch(
            instructions_file="AGENTS.md",
            run_command=run_command,
            parse_output=lambda stdout: (stdout, {}),
            install_command=install,
            files=dict(files or {}),
            env={"FAKE_MODEL": model, "FAKE_EFFORT": reasoning_effort or "", **(env or {})},
        )

    return HarnessSpec(
        id="fake",
        launch=launch,
        binary="fake",
        version="1",
        output_format=output_format,
        protected_env=protected_env or {},
    )


def _run(script: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the entry script in bash, as the proposer step runs it.

    Args:
        script: The entry script.
        tmp_path: The working folder.
        **env: Extra environment.

    Returns:
        The finished process.
    """
    return subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("harness", sorted(REGISTRY))
def test_no_registered_harness_puts_the_gateway_key_in_its_entry(harness: str) -> None:
    """The step log keeps the script, so the key goes only through the box env.

    Args:
        harness: The registered harness id.
    """
    script = harness_entry(REGISTRY[harness], "openrouter/m", _GATEWAY, None)

    assert _KEY not in script
    assert script.startswith(': "${APP_HARNESS_DIR:?')


def test_a_launch_that_puts_the_key_in_its_command_is_refused() -> None:
    """A command that names the key itself would leak it into the step log."""
    with pytest.raises(ValueError, match="gateway key"):
        harness_entry(_spec(run_command=f"agent --key {_KEY}"), "m", _GATEWAY, None)


def test_the_entry_writes_the_launch_files_under_the_harness_folder_with_the_box_key(tmp_path: Path) -> None:
    """The writer fills the key and URL slots from the box env, and nothing enters the working folder."""
    spec = _spec(
        files={"cfg/models.json": f'{{"url": "{_URL}", "key": "{_KEY}"}}'},
        run_command='cat "$APP_HARNESS_DIR/cfg/models.json"',
    )
    (tmp_path / "lab").mkdir()

    result = _run(
        harness_entry(spec, "m", _GATEWAY, None),
        tmp_path / "lab",
        APP_HARNESS_DIR=str(tmp_path / "lab" / "harness"),
        ASCENT_MODEL_KEY="box-key",
        ASCENT_MODEL_URL="http://127.0.0.1:9/v1",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == '{"url": "http://127.0.0.1:9/v1", "key": "box-key"}'
    assert sorted(path.name for path in (tmp_path / "lab").iterdir()) == ["harness"]


def test_the_entry_falls_back_to_the_gateway_url_when_the_box_sets_none(tmp_path: Path) -> None:
    """Without a box model proxy the files name the run's gateway URL."""
    spec = _spec(files={"u": _URL}, run_command='cat "$APP_HARNESS_DIR/u"')

    result = _run(harness_entry(spec, "m", _GATEWAY, None), tmp_path, APP_HARNESS_DIR=str(tmp_path / "h"))

    assert result.returncode == 0, result.stderr
    assert result.stdout == _URL


def test_the_entry_stops_when_the_step_sets_no_harness_folder(tmp_path: Path) -> None:
    """Without ``APP_HARNESS_DIR`` the files would land in an unknown place, so the entry fails first."""
    result = _run(harness_entry(_spec(run_command="echo ran"), "m", _GATEWAY, None), tmp_path)

    assert result.returncode != 0
    assert "ran" not in result.stdout
    assert "APP_HARNESS_DIR" in result.stderr


@pytest.mark.parametrize("name", ["/etc/passwd", "../out.json", "a/../../b"])
def test_a_launch_file_outside_the_harness_folder_is_refused(name: str) -> None:
    """A file path must stay inside ``$APP_HARNESS_DIR``.

    Args:
        name: The refused file path.
    """
    with pytest.raises(ValueError, match="relative path inside"):
        harness_entry(_spec(files={name: "x"}), "m", _GATEWAY, None)


def test_the_entry_exports_the_launch_env_escaped_and_skips_the_step_owned_names(tmp_path: Path) -> None:
    """Shell text in a value stays literal, the key becomes the box variable, and the step's own names stay."""
    spec = _spec(
        env={"ODD": 'a"$HOME`x`\\', "KEYED": f"Bearer {_KEY}", "ASCENT_MODEL": "launch-model"},
        run_command='printf "%s|%s|%s|%s" "$ODD" "$KEYED" "$ASCENT_MODEL" "$FAKE_MODEL"',
    )
    script = harness_entry(spec, "openrouter/m", _GATEWAY, None)

    assert "export ASCENT_MODEL=" not in script
    result = _run(
        script, tmp_path, APP_HARNESS_DIR=str(tmp_path / "h"), ASCENT_MODEL="step-model", ASCENT_MODEL_KEY="box-key"
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == 'a"$HOME`x`\\|Bearer box-key|step-model|openrouter/m'


def test_a_failed_install_stops_the_entry(tmp_path: Path) -> None:
    """The run command never starts after a failed install, and the exit code is the install's."""
    spec = _spec(install="exit 7", run_command="echo ran")

    result = _run(harness_entry(spec, "m", _GATEWAY, None), tmp_path, APP_HARNESS_DIR=str(tmp_path / "h"))

    assert result.returncode == 7
    assert "ran" not in result.stdout


@pytest.mark.parametrize("harness", ["pi", "codex"])
def test_a_failed_file_write_stops_the_harness_command(harness: str, tmp_path: Path) -> None:
    """The agent never starts without its config files, also when Codex gets a guard file.

    Args:
        harness: The registered harness id.
        tmp_path: The working folder.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, version in (("pi", "1.10.0"), ("codex", "codex-cli 0.153.0")):
        stub = bin_dir / name
        stub.write_text(f'#!/bin/sh\n[ "$1" = --version ] && echo "{version}" && exit 0\necho ran\n')
        stub.chmod(0o755)
    harness_dir = tmp_path / "h"
    # A folder in the place of the config file makes only the write fail; the guard copy still works.
    (harness_dir / {"pi": "pi/models.json", "codex": ".app/codex/config.toml"}[harness]).mkdir(parents=True)
    guard = tmp_path / "hooks.json"
    guard.write_text("{}")
    task = tmp_path / "task.md"
    task.write_text("task")

    result = subprocess.run(
        ["bash", "-c", harness_entry(REGISTRY[harness], "m", _GATEWAY, None)],
        cwd=tmp_path,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "APP_HARNESS_DIR": str(harness_dir),
            "APP_GUARD_CODEX": str(guard),
            "ASCENT_TASK": str(task),
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "ran" not in result.stdout


def _pi_end(stop_reason: str) -> str:
    """Build one Pi ``message_end`` line for an assistant reply.

    Args:
        stop_reason: The reply's ``stopReason``.

    Returns:
        The JSON line.
    """
    message = {"role": "assistant", "content": [{"type": "text", "text": "half"}], "stopReason": stop_reason}
    return json.dumps({"type": "message_end", "message": message})


def _opencode_step(reason: str) -> str:
    """Build one OpenCode ``step_finish`` line.

    Args:
        reason: The AI SDK finish reason.

    Returns:
        The JSON line.
    """
    return json.dumps({"type": "step_finish", "part": {"reason": reason}})


def _codex_failed(message: str) -> str:
    """Build one Codex ``turn.failed`` line.

    Args:
        message: The error message.

    Returns:
        The JSON line.
    """
    return json.dumps({"type": "turn.failed", "error": {"message": message}})


_CODEX_CUT = _codex_failed("Incomplete response returned, reason: max_output_tokens")


@pytest.mark.parametrize(
    ("output_format", "lines", "cut"),
    [
        ("pi", [_pi_end("length")], True),
        # A cut reply that the agent followed with a finished one is not a cut answer.
        ("pi", [_pi_end("length"), _pi_end("stop")], False),
        ("pi", [_pi_end("toolUse")], False),
        ("opencode", [_opencode_step("tool-calls"), _opencode_step("length")], True),
        ("opencode", [_opencode_step("stop")], False),
        ("codex", [_CODEX_CUT], True),
        ("codex", [_codex_failed("stream disconnected")], False),
        ("codex", [_CODEX_CUT, json.dumps({"type": "turn.completed"})], False),
        ("raw", [_pi_end("length")], False),
    ],
)
def test_a_reply_cut_at_the_output_limit_fails_the_live_step(
    output_format: str, lines: list[str], cut: bool, tmp_path: Path
) -> None:
    """A reply that the model's output limit cut is not a finished answer, so the step fails (SKY-1222).

    Args:
        output_format: The harness output format.
        lines: The JSON lines that the harness prints.
        cut: Whether the last reply is cut.
        tmp_path: The working folder.
    """
    output = tmp_path / "out.jsonl"
    output.write_text("\n".join(lines) + "\n")
    spec = _spec(run_command=f'cat "{output}"', output_format=output_format)

    result = _run(harness_entry(spec, "m", _GATEWAY, None), tmp_path, APP_HARNESS_DIR=str(tmp_path / "h"))

    assert result.stdout == output.read_text()
    assert (result.returncode != 0) is cut
    assert ("cut at its output limit" in result.stderr) is cut


@pytest.mark.parametrize(
    "line",
    [b"\xff\xfe not utf-8", b"[" * 100_000 + b"]" * 100_000],
    ids=["invalid-utf-8", "deeply-nested-json"],
)
def test_an_unreadable_output_line_does_not_fail_a_finished_step(line: bytes, tmp_path: Path) -> None:
    """A line that the check cannot parse is skipped, so a harness that exits 0 keeps a passed step (SKY-1222).

    Args:
        line: The output line that the check cannot parse.
        tmp_path: The working folder.
    """
    output = tmp_path / "out.jsonl"
    output.write_bytes(line + b"\n" + _pi_end("stop").encode() + b"\n")
    spec = _spec(run_command=f'cat "{output}"', output_format="pi")

    # Python reads text stdin strictly under a UTF-8 locale; macOS gives C.UTF-8 the lenient C behavior.
    locale = "C.UTF-8" if sys.platform.startswith("linux") else "en_US.UTF-8"
    result = subprocess.run(
        ["bash", "-c", harness_entry(spec, "m", _GATEWAY, None)],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "APP_HARNESS_DIR": str(tmp_path / "h"), "LC_ALL": locale},
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == output.read_bytes()


def test_the_live_step_keeps_the_harness_exit_code(tmp_path: Path) -> None:
    """A harness that fails keeps its own exit code and output after the cut check wraps it."""
    spec = _spec(run_command="echo partial; exit 5", output_format="pi")

    result = _run(harness_entry(spec, "m", _GATEWAY, None), tmp_path, APP_HARNESS_DIR=str(tmp_path / "h"))

    assert result.returncode == 5
    assert result.stdout == "partial\n"


def test_the_live_step_prompt_states_the_step_time_limit(tmp_path: Path) -> None:
    """The harness reads its prompt with the step limit, so the agent can finish before it (SKY-1222).

    Args:
        tmp_path: The working folder.
    """
    task = tmp_path / "task.md"
    task.write_text("Make it faster.")
    spec = _spec(run_command='cat "$ASCENT_TASK"')

    result = _run(
        harness_entry(spec, "m", _GATEWAY, None, timeout_seconds=1800),
        tmp_path,
        APP_HARNESS_DIR=str(tmp_path / "h"),
        ASCENT_TASK=str(task),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "Make it faster.\n\nStep limit: 1800 seconds. The step stops at this limit, so finish before it.\n"
    )


def test_an_entry_with_no_step_limit_leaves_the_prompt_as_it_is(tmp_path: Path) -> None:
    """Without a time limit the entry adds no line to the task file.

    Args:
        tmp_path: The working folder.
    """
    task = tmp_path / "task.md"
    task.write_text("task")

    result = _run(
        harness_entry(_spec(run_command='cat "$ASCENT_TASK"'), "m", _GATEWAY, None),
        tmp_path,
        APP_HARNESS_DIR=str(tmp_path / "h"),
        ASCENT_TASK=str(task),
    )

    assert result.stdout == "task"


def test_build_launch_keeps_the_model_id_and_adds_the_protected_env() -> None:
    """The model id stays as the run names it, the effort reaches the launch, and the protected env wins."""
    spec = _spec(env={"MODE": "open"}, protected_env={"MODE": "protected"})

    launch = build_launch(spec, "openrouter/vendor/m", _GATEWAY, "high")

    assert launch.env["FAKE_MODEL"] == "openrouter/vendor/m"
    assert launch.env["FAKE_EFFORT"] == "high"
    assert launch.env["MODE"] == "protected"
