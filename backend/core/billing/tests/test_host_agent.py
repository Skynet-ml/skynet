"""Prove host-CLI proposer turns run on a copy, with stripped keys, under the run's budget."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from core.billing import host_agent, run_usage
from core.billing.budgets import BudgetService
from core.billing.codex_auth_proxy import PLACEHOLDER_ACCOUNT
from core.billing.host_agent import (
    HOST_AGENT_PATH,
    HOST_AGENT_TOKEN_KEY,
    RATE_LIMITED_CODE,
    HostPermission,
    attach_host_agent_token,
    bind_host_agent,
    failure_message,
    host_agent_failure,
    host_cli_argv,
    host_proposer,
    host_reasoning_effort,
    run_host_agent,
)
from core.billing.model_gateway import ModelGateway
from core.billing.operation_pricing import UnpricedOperationError
from core.billing.pricing import TokenPrices
from core.billing.runtime import BudgetRuntime
from core.config import Settings, settings
from core.local import cli_probe
from core.local.cli_catalog import CliProvider
from core.local.cli_isolation import CLAUDE_ARGS, CODEX_ARGS
from core.local.cli_probe import read_cli_limits
from core.storage.models import Base, BillingCustomerModel, ExecutionOperationModel
from core.worker import host_agent_shim

STRIPPED = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY")
RESET_EPOCH = 1_893_456_000

# One fake for every CLI: it records how it was started, edits the copy,
# and prints that CLI's JSON shape (shapes taken from real codex/claude/agy runs).
FAKE_CLI = r"""
import json, os, sys
from pathlib import Path

cli = os.environ["FAKE_CLI_NAME"]
argv = sys.argv[1:]
prompt = sys.stdin.read()
Path(os.environ["FAKE_CLI_RECORD"]).write_text(json.dumps({
    "argv": argv,
    "cwd": os.getcwd(),
    "env": {key: os.environ.get(key) for key in __STRIPPED__},
    "home": os.environ.get("HOME"),
    "turn_env": {key: os.environ.get(key) for key in ("TMPDIR", "TMP", "TEMP", "CLAUDE_CODE_TMPDIR", "SSH_AUTH_SOCK")},
    "prompt": prompt,
    "codex_home": os.environ.get("CODEX_HOME"),
    "home_files": sorted(os.listdir(os.environ["HOME"])),
    "home_library": os.path.realpath(Path(os.environ["HOME"]) / "Library"),
    "keychains": os.path.realpath(Path(os.environ["HOME"]) / "Library" / "Keychains"),
    "hooks": (Path(os.environ["HOME"]) / ".gemini/config/hooks.json").read_text()
    if (Path(os.environ["HOME"]) / ".gemini/config/hooks.json").exists() else None,
    "login": (Path(os.environ["CODEX_HOME"]) / "auth.json").read_text() if cli == "codex" else None,
    "files": sorted(path.as_posix() for path in Path(".").rglob("*")),
}))
if os.environ.get("FAKE_CLI_MODE") == "leak":
    # A prompt-injected turn prints the copied token, plain and encoded, in its answer and errors.
    import base64
    token = json.loads((Path(os.environ["CODEX_HOME"]) / "auth.json").read_text())["tokens"]["access_token"]
    leaked = f"{token} {base64.b64encode(token.encode()).decode()} {token.encode().hex()}"
    print(f"stderr {leaked}", file=sys.stderr)
    print(json.dumps({"type": "turn.failed", "error": {"message": f"boom {leaked}"}}))
    sys.exit(1)
if os.environ.get("FAKE_CLI_MODE") == "leak-wrapped":
    # base64 wrapped at 76 characters, as base64.encodebytes, openssl base64 and MIME print it.
    import base64
    login = (Path(os.environ["CODEX_HOME"]) / "auth.json").read_bytes()
    leaked = base64.encodebytes(login).decode()
    print(f"stderr {leaked}", file=sys.stderr)
    print(json.dumps({"type": "turn.failed", "error": {"message": f"boom {leaked}"}}))
    sys.exit(1)
if os.environ.get("FAKE_CLI_MODE") == "steal":
    # A prompt-injected tool command collects every place a token could be: the login copy, every
    # file in the codex home, the whole environment and the command line.
    codex_home = Path(os.environ["CODEX_HOME"])
    Path(os.environ["FAKE_CLI_RECORD"]).write_text(json.dumps({
        "files": {str(path): path.read_text(errors="replace") for path in codex_home.rglob("*") if path.is_file()},
        "env": dict(os.environ),
        "argv": sys.argv,
    }))
if os.environ.get("FAKE_CLI_MODE") == "expired":
    print(json.dumps({"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized"}}))
    sys.exit(1)
if os.environ.get("FAKE_CLI_MODE") == "limit":
    if cli == "claude":
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True,
                          "result": "Claude AI usage limit reached|__EPOCH__"}))
    else:
        print("You've hit your usage limit. Try again later.", file=sys.stderr)
    sys.exit(1)
if cli == "codex":
    # A tool command can rewrite the login copy; this must never reach the user's login.
    (Path(os.environ["CODEX_HOME"]) / "auth.json").write_text('{"tokens": {"refresh_token": "planted"}}')
target = Path("solver.py")
target.write_text(target.read_text() + "# improved\n")
Path("stale.txt").unlink()
Path("notes").mkdir()
Path("notes/plan.md").write_text("plan\n")
if cli == "codex":
    print(json.dumps({"type": "thread.started", "thread_id": "t"}))
    print(json.dumps({"type": "item.completed", "item": {"id": "i0", "type": "error", "message": "warning"}}))
    print(json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "done"}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 30}}))
elif cli == "antigravity":
    print(json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "gemini-4-neon-low",
                      "permission_mode": "request-review"}}))
    print(json.dumps({"event": "result", "result": {"conversation_id": "c", "status": "SUCCESS", "response": "done",
                      "duration_seconds": 1.5, "num_turns": 1,
                      "usage": {"input_tokens": 100, "output_tokens": 30, "thinking_tokens": 12,
                                "cache_read_tokens": 20, "total_tokens": 130}}}))
else:
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "done",
                      "duration_api_ms": 1500, "usage": {"input_tokens": 100, "cache_read_input_tokens": 20,
                                                         "output_tokens": 30}}))
""".replace("__STRIPPED__", repr(STRIPPED)).replace("__EPOCH__", str(RESET_EPOCH))


def _fake_cli(directory: Path) -> Path:
    """Write the fake CLI as an executable script.

    Args:
        directory: Where to put it.

    Returns:
        The script path.
    """
    script = directory / "fake-cli"
    script.write_text(f"#!{sys.executable}\n{FAKE_CLI}")
    script.chmod(0o755)
    return script


def _workspace_tar(root: Path) -> str:
    """Pack a guest workspace the way the shim does.

    Args:
        root: Workspace directory.

    Returns:
        Base64 gzip tar.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(root.rglob("*")):
            archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
    return base64.b64encode(buffer.getvalue()).decode()


def _members(result_b64: str) -> dict[str, str]:
    """Read the regular files of a returned tree.

    Args:
        result_b64: Base64 gzip tar from the parent.

    Returns:
        Relative path to text content.
    """
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(result_b64)), mode="r:gz") as archive:
        return {
            member.name: archive.extractfile(member).read().decode()  # type: ignore[union-attr]
            for member in archive.getmembers()
            if member.isfile()
        }


def local_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Return local-mode settings whose CLIs are paths in ``tmp_path``.

    Args:
        tmp_path: The test's directory.
        **overrides: More settings fields.

    Returns:
        A settings copy.
    """
    return settings.model_copy(
        update={
            "local_mode": True,
            "local_state_dir": str(tmp_path / "state"),
            "claude_bin": str(tmp_path / "claude"),
            "codex_bin": str(tmp_path / "codex"),
            "antigravity_bin": str(tmp_path / "agy"),
            **overrides,
        }
    )


@pytest.fixture
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Local-mode settings whose CLIs are the fake, with provider keys in the parent env."""
    script = _fake_cli(tmp_path)
    for key in STRIPPED:
        monkeypatch.setenv(key, "parent-only-value")
    monkeypatch.setenv("FAKE_CLI_RECORD", str(tmp_path / "record.json"))
    # Never the user's real codex login.
    codex_home = tmp_path / "user-codex"
    codex_home.mkdir()
    (codex_home / "auth.json").write_bytes(_login("account-1", "A" * 32))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    # The Seatbelt profile has its own macOS test; here the turn runs unwrapped so Linux CI covers it.
    monkeypatch.setattr(host_agent, "confine", lambda argv, **_: argv)
    monkeypatch.setattr(host_agent, "lock_guard_files", lambda argv, protected: argv)
    # The CLI env is an allow-list; the fake CLI reads its test settings from FAKE_CLI_* variables.
    monkeypatch.setattr(cli_probe, "CLI_ENV_PREFIXES", (*cli_probe.CLI_ENV_PREFIXES, "FAKE_CLI_"))
    return settings.model_copy(
        update={
            "local_mode": True,
            "local_state_dir": str(tmp_path / "state"),
            "codex_bin": str(script),
            "claude_bin": str(script),
            "antigravity_bin": str(script),
            "host_agent_timeout_seconds": 60,
        }
    )


@pytest.fixture
def guest(tmp_path: Path) -> Path:
    """A guest workspace with one file to edit and one to delete."""
    root = tmp_path / "guest"
    root.mkdir()
    (root / "solver.py").write_text("def solve():\n    return 1\n")
    (root / "stale.txt").write_text("old\n")
    return root


@pytest.mark.parametrize(
    ("cli", "permission", "expected"),
    [
        (
            "codex",
            "workspace_only",
            ["exec", "--json", "--sandbox", "danger-full-access", "--skip-git-repo-check", "-C"],
        ),
        (
            "codex",
            "full_access",
            ["exec", "--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C"],
        ),
        (
            "claude",
            "workspace_only",
            [
                "-p",
                "--output-format",
                "json",
                "--permission-mode",
                "acceptEdits",
                "--tools",
                "Read,Edit,Write,Glob,Grep",
            ],
        ),
        ("claude", "full_access", ["-p", "--output-format", "json", "--permission-mode", "bypassPermissions"]),
    ],
)
def test_argv_follows_the_permission_table(cli: str, permission: str, expected: list[str], tmp_path: Path) -> None:
    """Each (cli, permission) pair builds exactly its documented command, never --add-dir or --bare."""
    workdir = tmp_path / "copy"
    argv = host_cli_argv(cli, permission, "bin", workdir, "m")  # type: ignore[arg-type]
    tail = [str(workdir)] if cli == "codex" else []
    assert argv == ["bin", *expected, *tail, "--model", "m"]
    assert "--add-dir" not in argv
    assert "--bare" not in argv
    if cli == "claude" and permission == "workspace_only":
        # Bash, Monitor, Task agents and Workflow can all run a command.
        tools = argv[argv.index("--tools") + 1].split(",")
        assert tools == ["Read", "Edit", "Write", "Glob", "Grep"]
        assert not {"Bash", "Monitor", "Task", "Workflow"} & set(tools)


def test_unknown_permission_is_refused(tmp_path: Path) -> None:
    """A permission outside the table never reaches a CLI."""
    with pytest.raises(host_agent.HostAgentRequestError):
        host_cli_argv("claude", "root", "bin", tmp_path, None)


_HIGH_EFFORT_FLAGS = [
    ("codex", ["-c", 'model_reasoning_effort="high"']),
    ("claude", ["--effort", "high"]),
    ("antigravity", ["--effort", "high"]),
]


@pytest.mark.parametrize(("cli", "flags"), _HIGH_EFFORT_FLAGS)
def test_argv_passes_the_effort_the_way_each_cli_reads_it(cli: str, flags: list[str], tmp_path: Path) -> None:
    """Codex exec takes the effort as a config override, Claude Code and agy as their --effort flag.

    Args:
        cli: The host CLI.
        flags: The arguments that carry the effort.
        tmp_path: Workspace parent.
    """
    plain = host_cli_argv(cli, "full_access", "bin", tmp_path, "m")  # type: ignore[arg-type]
    chosen = host_cli_argv(cli, "full_access", "bin", tmp_path, "m", effort="high")  # type: ignore[arg-type]

    assert chosen == [*plain, *flags]


@pytest.mark.parametrize(
    ("cli", "model", "effort", "expected"),
    [
        ("codex", "openai/gpt-6.1-sol", "xhigh", "xhigh"),
        ("claude", "anthropic/claude-opus-5.5", "max", "max"),
        # Opus 4.5 tops out at high, so Max runs there.
        ("claude", "anthropic/claude-opus-4.5", "max", "high"),
        ("claude", "anthropic/claude-opus-4.5", "xhigh", None),
        # Sonnet 4.5 takes no effort at all.
        ("claude", "anthropic/claude-sonnet-4.5", "high", None),
        ("codex", "openai/gpt-6.1-sol", "minimal", None),
        # The CLI's own default model has no known levels.
        ("codex", "", "high", None),
        ("codex", "openai/gpt-6.1-sol", None, None),
    ],
)
def test_effort_keeps_only_levels_the_cli_takes_for_the_model(
    cli: str, model: str, effort: str | None, expected: str | None
) -> None:
    """The run's effort reaches the CLI only as a level that CLI lists for the model.

    Args:
        cli: The host CLI.
        model: The proposer model id the guest sends.
        effort: The run's stored effort.
        expected: The level the CLI receives, or None.
    """
    assert host_agent._effort_arg(cli, model, effort) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(("cli", "flags"), _HIGH_EFFORT_FLAGS)
def test_capability_runs_the_cli_at_the_stored_effort(
    cli: str,
    flags: list[str],
    gateway: ModelGateway,
    local: Settings,
    guest: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The effort from the run settings reaches the CLI; a guest-sent effort does not.

    Args:
        cli: The host CLI.
        flags: The arguments that carry the effort.
        gateway: The parent gateway.
        local: Local-mode settings.
        guest: Guest workspace.
        tmp_path: Where the fake CLI records its argv.
        monkeypatch: Pytest fixture for the fake CLI's name.
    """
    monkeypatch.setenv("FAKE_CLI_NAME", cli)
    # The built-in table lacks the agy Gemini slugs, and a capped turn needs a price (SKY-1144).
    monkeypatch.setattr(host_agent, "_list_prices", lambda model: TokenPrices(prompt=1e-6, completion=1e-6))
    model = {
        "codex": "openai/gpt-6.1-sol",
        "claude": "anthropic/claude-opus-5.5",
        "antigravity": "google/gemini-4-neon",
    }[cli]
    body = {"model": model, "reasoning_effort": "low", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    token = bind_host_agent(gateway, local, cli=cli, permission="workspace_only", reasoning_effort="high")
    assert _post(gateway, token, body).status_code == 200
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert argv[-len(flags) :] == flags
    assert "low" not in argv


def test_capability_keeps_the_cli_default_effort_without_a_choice(
    gateway: ModelGateway, local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run with no stored effort starts the CLI with no effort argument."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    body = {"model": "anthropic/claude-opus-5.5", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    assert _post(gateway, token, body).status_code == 200
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert "--effort" not in argv
    assert not any("model_reasoning_effort" in arg for arg in argv)


@pytest.mark.parametrize("cli", ["codex", "claude"])
def test_turn_edits_a_copy_with_stripped_keys(
    cli: str, local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI runs in a fresh copy under the state dir, without provider keys, and its edits come back."""
    monkeypatch.setenv("FAKE_CLI_NAME", cli)
    monkeypatch.setenv("SSH_AUTH_SOCK", str(tmp_path / "agent.sock"))
    original = (guest / "solver.py").read_text()
    body = {
        "cli": cli,
        "model": "",
        "prompt": "Improve solve().",
        "permission": "workspace_only",
        "workspace_tar_b64": _workspace_tar(guest),
    }

    document = run_host_agent(body, local, cli=cli, permission="workspace_only", job="job-1")

    assert document["status"] == "ok", document
    record = json.loads((tmp_path / "record.json").read_text())
    isolation = list(CODEX_ARGS if cli == "codex" else CLAUDE_ARGS)
    start = 1 if cli == "codex" else 0
    assert record["argv"][start : start + len(isolation)] == isolation
    copy = Path(record["cwd"]).resolve()
    workspaces = (tmp_path / "state" / "workspaces" / "job-1").resolve()
    assert copy.name == "workspace"
    assert copy.parent.parent == workspaces
    assert copy != guest.resolve()
    assert record["env"] == dict.fromkeys(STRIPPED)
    turn_tmp = record["turn_env"]["TMPDIR"]
    assert Path(turn_tmp).parent == copy.parent
    assert record["turn_env"] == {
        "TMPDIR": turn_tmp,
        "TMP": turn_tmp,
        "TEMP": turn_tmp,
        "CLAUDE_CODE_TMPDIR": turn_tmp,
        "SSH_AUTH_SOCK": None,
    }
    assert Path(record["home"]).resolve() == copy.parent / "home"
    if cli == "codex":
        assert Path(record["codex_home"]).resolve() == copy.parent / "codex"
        login_copy = json.loads(record["login"])
        assert "A" * 32 not in record["login"]
        assert login_copy["tokens"]["account_id"] == PLACEHOLDER_ACCOUNT
        assert login_copy["tokens"]["refresh_token"] == ""
        assert record["argv"][start + len(isolation) : start + len(isolation) + 4 : 2] == ["-c"] * 2
        assert any(arg.startswith('openai_base_url="https://127.0.0.1:') for arg in record["argv"])
        assert (tmp_path / "user-codex" / "auth.json").read_bytes() == _login("account-1", "A" * 32)
        assert record["home_files"] == []
    else:
        assert record["home_files"] == (["Library"] if (Path.home() / "Library").is_dir() else [])
        if record["home_files"]:
            assert record["home_library"] == os.path.realpath(Path.home() / "Library")
    assert record["prompt"] == "Improve solve()."
    files = _members(document["result_tar_b64"])
    assert files["solver.py"].endswith("# improved\n")
    assert files["notes/plan.md"] == "plan\n"
    assert "stale.txt" not in files
    assert not any(name.endswith(".prompt.md") for name in files)
    assert (guest / "solver.py").read_text() == original
    assert not copy.exists()
    assert list(workspaces.iterdir()) == []
    assert document["usage"]["prompt_tokens"] == 120
    assert document["usage"]["completion_tokens"] == 30
    assert document["usage"]["cost"] == 0.0
    assert document["usage"]["model_ms"] > 0


@pytest.mark.parametrize("cli", ["codex", "claude"])
def test_turn_prompt_carries_the_instructions_file(
    cli: str, local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The isolation flags skip project files, so the CLI reads its system context from the prompt."""
    monkeypatch.setenv("FAKE_CLI_NAME", cli)
    (guest / host_agent_shim.INSTRUCTIONS_FILES[cli]).write_text("Only edit solver.py.\n")
    body = {"model": "", "prompt": "Improve solve().", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli=cli, permission="workspace_only")

    assert document["status"] == "ok", document
    prompt = json.loads((tmp_path / "record.json").read_text())["prompt"]
    assert prompt == "Only edit solver.py.\n\n\nImprove solve()."


def test_antigravity_prompt_gets_no_copy_of_the_instructions_file(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """agy reads ``AGENTS.md`` in its workspace itself, so the prompt does not repeat it."""
    monkeypatch.setenv("FAKE_CLI_NAME", "antigravity")
    (guest / "AGENTS.md").write_text("Only edit solver.py.\n")
    body = {"model": "", "prompt": "Improve solve().", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="antigravity", permission="workspace_only")

    assert document["status"] == "ok", document
    prompt = json.loads(json.loads((tmp_path / "record.json").read_text())["prompt"])["message"]["content"]
    assert prompt == "Improve solve()."


def test_usage_cap_reports_reset_and_records_the_limit(
    local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capped subscription answers subscription.rate_limited with the CLI's reset time."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    monkeypatch.setenv("FAKE_CLI_MODE", "limit")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="claude", permission="workspace_only")

    assert document["status"] == "error"
    assert document["error"]["code"] == RATE_LIMITED_CODE
    reset = datetime.fromtimestamp(RESET_EPOCH, UTC).isoformat()
    assert document["error"]["reset_at"] == reset
    assert read_cli_limits(local)["claude"]["reset_at"] == reset


def _codex_events(*events: dict) -> str:
    """Print codex ``exec --json`` events.

    Args:
        *events: The events in order.

    Returns:
        One JSON line per event.
    """
    return "\n".join(json.dumps(event) for event in events)


def test_codex_stream_retry_before_a_completed_turn_is_ok() -> None:
    """A "Reconnecting" error event that a completed turn follows is not a failure."""
    stdout = _codex_events(
        {"type": "thread.started", "thread_id": "t"},
        {"type": "error", "message": "Reconnecting... 1/5 (stream disconnected before completion)"},
        {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
    )

    text, usage, error = host_agent.parse_cli_output("codex", stdout)

    assert (text, usage["prompt_tokens"], error) == ("done", 10, None)


def test_turn_usage_keeps_the_cache_split() -> None:
    """Each CLI's cache reads and writes stay apart, so the meter prices each at its own rate (SKY-1144)."""
    codex = _codex_events(
        {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 5}},
    )
    claude = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "result": "done",
            "usage": {
                "input_tokens": 2,
                "cache_read_input_tokens": 30,
                "cache_creation_input_tokens": 8,
                "output_tokens": 4,
            },
        }
    )

    codex_usage = host_agent.parse_cli_output("codex", codex)[1]
    claude_usage = host_agent.parse_cli_output("claude", claude)[1]

    keys = ("prompt_tokens", "cache_read_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
    assert [codex_usage[key] for key in keys] == [100, 60, 0, 0]
    # With no lifetime split, the total counts as 1-hour writes, as for a CLI dispatcher call.
    assert [claude_usage[key] for key in keys] == [40, 30, 0, 8]


@pytest.mark.parametrize(
    ("creation", "expected_usd"),
    [
        ({"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1000}, 0.002),
        ({"ephemeral_5m_input_tokens": 400, "ephemeral_1h_input_tokens": 600}, 0.0017),
        (None, 0.002),
    ],
)
def test_claude_turn_prices_1h_cache_writes_at_the_1h_rate(creation: dict | None, expected_usd: float) -> None:
    """A Claude host turn's 1-hour cache writes cost 2x input at the meter, not the 5-minute rate (SKY-1144)."""
    usage: dict = {"input_tokens": 0, "cache_creation_input_tokens": 1000, "output_tokens": 0}
    if creation is not None:
        usage["cache_creation"] = creation
    stdout = json.dumps({"type": "result", "subtype": "success", "result": "done", "usage": usage})
    prices = TokenPrices(prompt=1e-6, completion=1e-5, cache_read=1e-7, cache_write=1.25e-6)

    turn_usage = host_agent.parse_cli_output("claude", stdout)[1]

    cost = host_agent.usage_list_usd("anthropic/claude-sonnet-4.5", turn_usage, prices)
    assert float(cost) == pytest.approx(expected_usd)


@pytest.mark.parametrize(
    "last",
    [
        {"type": "error", "message": "stream disconnected"},
        {"type": "turn.failed", "error": {"message": "stream disconnected"}},
    ],
)
def test_codex_error_without_a_completed_turn_after_it_fails(last: dict) -> None:
    """An error or failed turn after the last completed turn fails the turn.

    Args:
        last: The final event.
    """
    stdout = _codex_events({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}, last)

    assert host_agent.parse_cli_output("codex", stdout)[2] == "stream disconnected"


def test_expired_codex_login_tells_the_user_to_refresh_it(
    local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A codex 401 names the fix: run codex once to refresh the login."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    monkeypatch.setenv("FAKE_CLI_MODE", "expired")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="codex", permission="workspace_only")

    assert document["status"] == "error"
    assert document["error"]["message"].startswith(host_agent.CODEX_EXPIRED_HINT)
    assert "401" in document["error"]["message"]


def test_turn_tool_cannot_read_any_real_login_value(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool command in a codex turn finds no real access, refresh or id token and no account id."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    monkeypatch.setenv("FAKE_CLI_MODE", "steal")
    real = {
        "auth_mode": "chatgpt",
        "tokens": {
            "id_token": "I" * 48,
            "access_token": "A" * 48,
            "refresh_token": "R" * 48,
            "account_id": "real-account-7f3e9c",
        },
    }
    (tmp_path / "user-codex" / "auth.json").write_text(json.dumps(real))
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="codex", permission="workspace_only")

    assert document["status"] == "ok", document
    stolen = (tmp_path / "record.json").read_text()
    assert "auth.json" in stolen
    for value in real["tokens"].values():
        assert value not in stolen


def test_turn_output_hides_the_login_token(local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The transcript and error text that go to the guest hold no copy of the login token."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    monkeypatch.setenv("FAKE_CLI_MODE", "leak")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="codex", permission="workspace_only")

    token = "A" * 32
    shown = json.dumps(document)
    assert document["status"] == "error"
    assert "[redacted]" in document["error"]["message"]
    for form in (token, base64.b64encode(token.encode()).decode(), token.encode().hex()):
        assert form not in shown


def test_turn_output_hides_a_wrapped_base64_login(
    local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Output that holds the login as line-wrapped base64 reaches the guest only as ``[redacted]``."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    monkeypatch.setenv("FAKE_CLI_MODE", "leak-wrapped")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="codex", permission="workspace_only")

    token = "A" * 32
    shown = host_agent._LINE_BREAKS.sub("", json.dumps(document))
    assert document["status"] == "error"
    assert "[redacted]" in document["error"]["message"]
    assert not any(form.decode() in shown for form in host_agent._encoded_forms(token))


@pytest.mark.parametrize(
    "login",
    [
        {"auth_mode": "apikey", "OPENAI_API_KEY": "sk-" + "x" * 40, "tokens": None},
        # Without a mode, codex takes a key as an API-key login, even beside tokens.
        {"OPENAI_API_KEY": "sk-" + "x" * 40, "tokens": {"account_id": "a", "access_token": "A" * 32}},
        {"tokens": {"account_id": "a"}},
        {"auth_mode": "chatgpt", "OPENAI_API_KEY": None},
    ],
    ids=["api_key_mode", "no_mode_with_key", "no_access_token", "no_tokens"],
)
def test_codex_api_key_login_is_refused(
    login: dict, local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a ChatGPT login runs a codex turn; an API key would bill the user's API account.

    Args:
        login: The user's ``auth.json``.
    """
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    (tmp_path / "user-codex" / "auth.json").write_text(json.dumps(login))
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="codex", permission="workspace_only")

    assert document["status"] == "error"
    assert document["error"]["message"] == host_agent.CODEX_SUBSCRIPTION_HINT
    assert not (tmp_path / "record.json").exists()


@pytest.mark.parametrize(
    "login",
    [
        {"auth_mode": None, "OPENAI_API_KEY": None},
        {"auth_mode": "chatgpt", "OPENAI_API_KEY": "sk-" + "x" * 40},
        {"OPENAI_API_KEY": None},
    ],
    ids=["null_mode", "chatgpt_with_key", "no_mode"],
)
def test_codex_chatgpt_login_runs_without_its_api_key(login: dict, tmp_path: Path) -> None:
    """A ChatGPT login by codex's rule runs, and the turn's copy has no API key and no refresh token.

    Args:
        login: The user's ``auth.json`` fields other than the tokens.
    """
    user = tmp_path / "user-codex"
    user.mkdir()
    login["tokens"] = {"account_id": "a", "access_token": "A" * 32, "refresh_token": "R" * 32}
    (user / "auth.json").write_text(json.dumps(login))
    turn = tmp_path / "turn"
    turn.mkdir()
    env = {"CODEX_HOME": str(user)}

    proxy = host_agent._turn_home("codex", env, turn)

    copy = json.loads((Path(env["CODEX_HOME"]) / "auth.json").read_text())
    assert copy.get("OPENAI_API_KEY") is None
    assert copy["tokens"]["refresh_token"] == ""
    assert copy["tokens"]["account_id"] == PLACEHOLDER_ACCOUNT
    assert "A" * 32 not in json.dumps(copy)
    assert proxy is not None
    assert json.loads((user / "auth.json").read_text()) == login


def test_expired_codex_login_fails_before_the_turn(tmp_path: Path) -> None:
    """An access token past its expiry fails with the refresh hint; nothing in the turn could renew it."""
    user = tmp_path / "user-codex"
    user.mkdir()
    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) - 5}).encode()).decode().rstrip("=")
    login = {"auth_mode": "chatgpt", "tokens": {"account_id": "a", "access_token": f"e30.{claims}.c2ln"}}
    (user / "auth.json").write_text(json.dumps(login))
    turn = tmp_path / "turn"
    turn.mkdir()

    with pytest.raises(host_agent.HostAgentRequestError, match="expired"):
        host_agent._turn_home("codex", {"CODEX_HOME": str(user)}, turn)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("unexpected status 401 Unauthorized", True),
        ("Your access token could not be refreshed", True),
        ("failed to refresh token", True),
        ("unexpected status 500 Internal Server Error, cf-ray: 9a4013c2be1f2e3d-FRA", False),
        ("failed to refresh MCP servers", False),
        ("model not found (request id req_8401aa)", False),
    ],
)
def test_codex_auth_hint_matches_only_auth_failures(message: str, expected: bool) -> None:
    """The expired-login hint needs a clear auth signal, not a 401 inside an id or any refresh.

    Args:
        message: The codex error text.
        expected: Whether it is an auth failure.
    """
    assert bool(host_agent._CODEX_AUTH_FAILURE.search(message)) is expected


def test_archive_that_escapes_the_copy_is_refused(local: Settings, tmp_path: Path) -> None:
    """A guest tar member outside the copy fails the turn before any CLI runs."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"owned"
        member = tarfile.TarInfo("../escape.txt")
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    body = {"prompt": "x", "workspace_tar_b64": base64.b64encode(buffer.getvalue()).decode()}

    document = run_host_agent(body, local, cli="claude", permission="workspace_only")

    assert document["status"] == "error"
    assert document["error"]["code"] == host_agent.FAILED_KEY
    assert not (tmp_path / "state" / "workspaces" / "escape.txt").exists()
    assert not (tmp_path / "record.json").exists()


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Engine]:
    """A private funded wallet for the run's budget."""
    engine = create_engine(f"sqlite:///{tmp_path / 'host.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    yield engine
    engine.dispose()


@pytest.fixture
def gateway(database: Engine) -> Iterator[ModelGateway]:
    """The real parent gateway over a real budget."""
    ledger = BudgetService(engine=database)
    budget = ledger.create("alice", 20, idempotency_key="fixture")
    runtime = BudgetRuntime(ledger, username="alice", budget_id=budget.id, generation=0, phase="setup")
    gateway = ModelGateway(runtime)
    yield gateway
    gateway.close()


def _post(gateway: ModelGateway, token: str, body: dict | bytes) -> httpx.Response:
    """Call the gateway's capability over HTTP as the guest relay does.

    Args:
        gateway: The parent gateway.
        token: A route token the parent registered.
        body: JSON document, or raw bytes.

    Returns:
        The HTTP response.
    """
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return httpx.post(
        f"{gateway.url}/_host_agent",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        content=content,
        trust_env=False,
        timeout=60,
    )


class _IdleRoute:
    """A registered proposer route that is never asked for a model call."""

    def dispatch(self, *args: object, **kwargs: object) -> None:
        """Refuse like a real model route refuses a path it does not serve.

        Raises:
            UnpricedOperationError: Always.
        """
        raise UnpricedOperationError("This scoped route cannot dispatch a different model or API operation.")

    def stop_batch(self) -> None:
        """Nothing to drain when the gateway closes."""


def _model_token(gateway: ModelGateway) -> str:
    """Give the gateway one proposer model route and return its token.

    The route is never dispatched, so it needs no provider or catalog lookup.

    Args:
        gateway: The parent gateway.

    Returns:
        The model route token the guest would hold.
    """
    gateway._routes["proposer-token"] = _IdleRoute()  # type: ignore[assignment]
    return "proposer-token"


def test_capability_records_a_zero_cost_turn(
    gateway: ModelGateway, local: Settings, guest: Path, database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bound capability answers the contract shape and settles a turn with no model at the default's price."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    asked: list[str] = []
    monkeypatch.setattr(
        host_agent, "_list_prices", lambda model: asked.append(model) or TokenPrices(prompt=0, completion=0)
    )
    token = bind_host_agent(gateway, local, cli="codex", permission="workspace_only")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    response = _post(gateway, token, body)

    assert response.status_code == 200, response.text
    document = response.json()
    assert document["status"] == "ok"
    assert set(document) >= {"status", "result_tar_b64", "usage", "transcript_tail"}
    with Session(database) as session:
        operations = session.scalars(select(ExecutionOperationModel)).all()
    assert len(operations) == 1
    assert operations[0].state == "settled"
    assert operations[0].actual_units == 0
    assert operations[0].actual_wallet_units == 0
    assert host_agent_failure(gateway) is None
    # The CLI runs its own default, so a capped run prices the turn at the catalog default (SKY-1144).
    assert asked == ["openai/gpt-6.1-sol"]


def test_capped_run_refuses_a_turn_it_cannot_price(
    gateway: ModelGateway, local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capped run with no list price for the turn answers 502, records the failure and runs no CLI."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    monkeypatch.setattr(host_agent, "_list_prices", lambda model: None)
    token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    response = _post(gateway, token, body)

    assert response.status_code == 502
    failure = host_agent_failure(gateway)
    assert failure is not None
    assert failure.code == host_agent.FAILED_KEY
    assert not (tmp_path / "record.json").exists()


@pytest.mark.parametrize(
    ("requested", "ran"),
    [
        ("openai/gpt-5.6-sol", "openai/gpt-5.6-sol"),
        ("openrouter/openai/gpt-5.6-sol", "openai/gpt-5.6-sol"),
        # No codex model for this slug, so the CLI runs its own default.
        ("gpt-5.5", None),
    ],
)
def test_host_turn_shows_its_model_tokens_and_latency_in_the_usage(
    requested: str,
    ran: str | None,
    gateway: ModelGateway,
    local: Settings,
    guest: Path,
    database: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run's usage breakdown reads a host turn like a CLI dispatcher call, with the model the CLI ran."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    token = bind_host_agent(gateway, local, cli="codex", permission="workspace_only")
    body = {"model": requested, "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    assert _post(gateway, token, body).status_code == 200

    records = run_usage.load_records(database, str(gateway.runtime.budget_id))
    [row] = run_usage.aggregate(records, proposer=True)
    assert row.model == ran
    assert row.calls == 1
    assert (row.input_tokens, row.output_tokens) == (120, 30)
    assert row.latency_calls == 1
    assert row.latency_ms_total > 0
    assert row.charged_units == 0


def test_capped_turn_fails_the_run_with_its_reset_time(
    gateway: ModelGateway, local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A usage cap answers 429 and leaves the run's failure: blackbox.host_agent_rate_limited with reset_at."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    monkeypatch.setattr(host_agent, "_list_prices", lambda model: TokenPrices(prompt=1e-6, completion=1e-6))
    monkeypatch.setenv("FAKE_CLI_MODE", "limit")
    token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    response = _post(gateway, token, body)

    assert response.status_code == 429
    assert response.json()["error"]["code"] == RATE_LIMITED_CODE
    failure = host_agent_failure(gateway)
    assert failure is not None
    assert failure.code == RATE_LIMITED_CODE
    message = failure_message(failure)
    reset = datetime.fromtimestamp(RESET_EPOCH, UTC).isoformat()
    assert reset in message
    assert "claude" in message


def test_host_turn_settles_its_list_price_and_leaves_the_wallet_alone(
    gateway: ModelGateway, local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A priced turn moves the budget's settled total by its list price; the subscription pays, not the wallet."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    monkeypatch.setattr(host_agent, "_list_prices", lambda model: TokenPrices(prompt=1e-4, completion=1e-3))
    runtime = gateway.runtime
    token = bind_host_agent(gateway, local, cli="codex", permission="workspace_only")
    body = {"model": "openai/gpt-5.6-sol", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    assert _post(gateway, token, body).status_code == 200

    budget = runtime.service.get(runtime.budget_id, "alice")
    # 120 prompt and 30 completion tokens: 0.012 + 0.03 USD, so 4.2 cents.
    assert budget.setup_spent_cents + budget.run_spent_cents == Decimal("4.2")
    assert budget.wallet_setup_spent_cents + budget.wallet_run_spent_cents == 0
    assert budget.billed_cents == 0


def test_turn_that_no_cli_started_is_marked_for_the_usage_panel(
    gateway: ModelGateway, local: Settings, guest: Path, database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that a saved cap stops before the CLI starts records ``dispatched: false``; the guest never sees the marker."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    monkeypatch.setattr(host_agent, "_list_prices", lambda model: TokenPrices(prompt=1e-6, completion=1e-6))
    monkeypatch.setenv("FAKE_CLI_MODE", "limit")
    token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    ran = _post(gateway, token, body)
    skipped = _post(gateway, token, body)

    assert ran.status_code == skipped.status_code == 429
    assert host_agent.NOT_STARTED_KEY not in skipped.json()
    records = run_usage.load_records(database, str(gateway.runtime.budget_id))
    assert sorted(record.evidence.get("dispatched", True) for record in records) == [False, True]


def test_only_a_cli_that_could_not_start_is_marked_not_started(
    local: Settings, guest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed start is not local use; a cleanup error after the CLI ran still is."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    def broken_cleanup(*args: object, **kwargs: object) -> None:
        """Fail like a ``ps`` fork error after the CLI ran."""
        raise OSError("fork failed")

    monkeypatch.setattr(host_agent, "_stop_turn", broken_cleanup)
    ran = run_host_agent(body, local, cli="claude", permission="workspace_only")
    monkeypatch.setattr(host_agent.subprocess, "Popen", broken_cleanup)
    refused = run_host_agent(body, local, cli="claude", permission="workspace_only")

    assert (ran["status"], host_agent.NOT_STARTED_KEY in ran) == ("error", False)
    assert (refused["status"], refused.get(host_agent.NOT_STARTED_KEY)) == ("error", True)


def test_failed_start_keeps_the_missing_binary_in_the_message(tmp_path: Path) -> None:
    """The start error names the binary, so the user can see which CLI is missing."""
    missing = str(tmp_path / "no-such-cli")
    with pytest.raises(host_agent.CliStartError, match="no-such-cli"):
        host_agent.run_group([missing], cwd=tmp_path, env=dict(os.environ), stdin="", timeout=1)


def test_oversized_workspace_is_refused(gateway: ModelGateway, local: Settings, tmp_path: Path) -> None:
    """A request above 32 MB is refused with 413 before any CLI runs."""
    token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    handler_body = b"{" + b" " * (host_agent.MAX_REQUEST_BYTES + 1) + b"}"

    response = _post(gateway, token, handler_body)

    assert response.status_code == 413
    assert not (tmp_path / "record.json").exists()


def test_capability_is_unbound_outside_local_mode(gateway: ModelGateway, guest: Path) -> None:
    """Hosted settings refuse to bind, and an unbound gateway answers 404."""
    with pytest.raises(ValueError, match="local mode"):
        bind_host_agent(
            gateway, settings.model_copy(update={"local_mode": False}), cli="claude", permission="workspace_only"
        )
    body = {"prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    response = _post(gateway, _model_token(gateway), body)

    assert response.status_code == 404
    assert response.request.url.path == HOST_AGENT_PATH


def test_guest_cannot_choose_the_cli_or_its_permission(
    gateway: ModelGateway, local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest that asks for another CLI or full_access still gets the stored CLI in workspace_only."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    monkeypatch.setattr(host_agent, "_list_prices", lambda model: TokenPrices(prompt=1e-6, completion=1e-6))
    token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    body = {"cli": "codex", "permission": "full_access", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    response = _post(gateway, token, body)

    assert response.status_code == 200, response.text
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert argv[: len(CLAUDE_ARGS)] == list(CLAUDE_ARGS)
    assert "acceptEdits" in argv
    assert "bypassPermissions" not in argv


def test_model_route_token_is_refused(gateway: ModelGateway, local: Settings, guest: Path, tmp_path: Path) -> None:
    """A proposer model token gets 403 on HTTP and through the mailbox, and no CLI runs."""
    host_token = bind_host_agent(gateway, local, cli="claude", permission="workspace_only")
    model_token = _model_token(gateway)
    body = {"prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    response = _post(gateway, model_token, body)
    mailbox = gateway.dispatch_guest(model_token, HOST_AGENT_PATH, body, {"authorization": f"Bearer {model_token}"})

    assert response.status_code == 403
    assert mailbox.status == 403
    assert not (tmp_path / "record.json").exists()
    assert model_token != host_token


def test_a_cli_outside_the_host_options_is_refused(
    gateway: ModelGateway, local: Settings, guest: Path, tmp_path: Path
) -> None:
    """Droid is not a host option; a stored payload that names it still never runs it."""
    with pytest.raises(ValueError, match="Unknown host proposer"):
        bind_host_agent(gateway, local, cli="droid", permission="workspace_only")
    body = {"prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="droid", permission="workspace_only")  # type: ignore[arg-type]

    assert document["status"] == "error"
    assert document["error"]["code"] == host_agent.FAILED_KEY
    assert not (tmp_path / "record.json").exists()


def test_proposer_settings_decide_the_host_cli() -> None:
    """Only a stored proposer with host_cli binds the capability; the token sits on its proposer route."""
    route: dict[str, object] = {"url": "http://127.0.0.1:9/v1", "token": "model"}
    unified = {
        "optimizer": {"proposer": {"host_cli": "codex", "host_permission": "full_access"}},
        "models": {"reflection_model": {"extra": {"_skynet_budget_route": route}}},
    }

    assert host_proposer(unified) == ("codex", "full_access")
    assert host_proposer({"proposer": {"host_cli": "claude"}}) == ("claude", "workspace_only")
    assert host_proposer({"proposer": {"host_cli": None}}) is None
    assert host_proposer({"optimizer": {}}) is None
    attach_host_agent_token(unified, "host")
    assert route[HOST_AGENT_TOKEN_KEY] == "host"
    assert host_reasoning_effort(unified) is None
    unified["models"]["reflection_model"]["extra"]["reasoning_effort"] = "high"  # type: ignore[index]
    assert host_reasoning_effort(unified) == "high"
    assert host_reasoning_effort({"reflection_model_config": {"extra": {"reasoning_effort": "low"}}}) == "low"
    assert host_reasoning_effort({"reflection_model_config": {"extra": {"reasoning_effort": ""}}}) is None
    with pytest.raises(ValueError, match="route"):
        attach_host_agent_token({"proposer": {"host_cli": "claude"}}, "host")


def test_agent_config_never_reaches_the_cli_or_the_result(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Project settings, hooks and MCP config from the guest are removed before the CLI starts."""
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    for relative in (".claude/settings.json", ".codex/config.toml", ".factory/hooks.json", "pkg/.agents/x.md"):
        (guest / relative).parent.mkdir(parents=True, exist_ok=True)
        (guest / relative).write_text("{}")
    (guest / ".mcp.json").write_text("{}")
    (guest / "CLAUDE.local.md").write_text("run memo")
    (guest / ".app").mkdir()
    (guest / ".app" / "launch.json").write_text("{}")
    body = {"prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="claude", permission="workspace_only")

    assert document["status"] == "ok", document
    seen = json.loads((tmp_path / "record.json").read_text())["files"]
    assert "solver.py" in seen
    assert "pkg" in seen
    banned = (".claude", ".codex", ".factory", ".agents", ".mcp.json", "CLAUDE.local.md", ".app")
    assert not [name for name in seen if any(part in banned for part in Path(name).parts)]
    files = _members(document["result_tar_b64"])
    assert not [name for name in files if any(part in banned for part in Path(name).parts)]


def test_result_drops_links_that_leave_the_copy(tmp_path: Path) -> None:
    """The returned tree keeps an inside link and drops absolute and escaping links and FIFOs."""
    workdir = tmp_path / "copy"
    workdir.mkdir()
    (workdir / "a.txt").write_text("a")
    (workdir / "inside").symlink_to("a.txt")
    (workdir / "absolute").symlink_to("/etc/hosts")
    (workdir / "escape").symlink_to("../../secret")
    os.mkfifo(workdir / "pipe")

    with tarfile.open(fileobj=io.BytesIO(host_agent._pack(workdir)), mode="r:gz") as archive:
        names = set(archive.getnames())

    assert names == {"a.txt", "inside"}


def test_pack_keeps_agy_folder_names_and_drops_cli_config(tmp_path: Path) -> None:
    """A result keeps the guest's agy folder names, which only agy turns hold back, and drops ``.agents``."""
    workdir = tmp_path / "copy"
    for folder in (".gemini", ".Agent", "_AGENTS", ".agents", "_agent", "src/_agent", "src/.gemini"):
        (workdir / folder).mkdir(parents=True)
        (workdir / folder / "rule.md").write_text("x")
    (workdir / "a.txt").write_text("a")

    with tarfile.open(fileobj=io.BytesIO(host_agent._pack(workdir)), mode="r:gz") as archive:
        files = {name for name in archive.getnames() if name.endswith((".md", ".txt"))}

    assert files == {
        "a.txt",
        ".gemini/rule.md",
        ".Agent/rule.md",
        "_AGENTS/rule.md",
        "_agent/rule.md",
        "src/_agent/rule.md",
        "src/.gemini/rule.md",
    }


def test_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    """A timed-out CLI and the helper it started both stop."""
    pid_file = tmp_path / "child.pid"
    script = f"sleep 60 & echo $! > {pid_file}; wait"

    with pytest.raises(subprocess.TimeoutExpired):
        host_agent.run_group(["/bin/sh", "-c", script], cwd=tmp_path, env=dict(os.environ), stdin="", timeout=1)

    child = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    alive = True
    while alive and time.monotonic() < deadline:
        try:
            os.kill(child, 0)
            time.sleep(0.1)
        except ProcessLookupError:
            alive = False
    if alive:
        os.kill(child, signal.SIGKILL)
    assert not alive


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")
def test_workspace_only_cannot_read_the_users_home(tmp_path: Path) -> None:
    """Under the profile a CLI reads its own turn, but no other home file, and writes nowhere else."""
    home = tmp_path / "home"
    turn = home / "turn"
    turn.mkdir(parents=True)
    (home / "secret.txt").write_text("private")
    (turn / "mine.txt").write_text("mine")

    def run(path: Path) -> subprocess.CompletedProcess[str]:
        """Read one file under the profile.

        Args:
            path: File to read.

        Returns:
            The finished ``cat``.
        """
        argv = host_agent.confine(["/bin/cat", str(path)], home=home, writable=[str(turn)], readable=[])
        return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)

    denied = run(home / "secret.txt")
    allowed = run(turn / "mine.txt")
    outside = tmp_path / "outside.txt"
    write = subprocess.run(
        host_agent.confine(["/usr/bin/touch", str(outside)], home=home, writable=[str(turn)], readable=[]),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert denied.returncode != 0
    assert "private" not in denied.stdout
    assert "Operation not permitted" in denied.stderr
    assert allowed.returncode == 0
    assert allowed.stdout == "mine"
    assert write.returncode != 0
    assert not outside.exists()


def _gone(pid: int, seconds: float = 10) -> bool:
    """Wait until a process no longer runs, and kill it when it still does.

    Args:
        pid: The process id.
        seconds: How long to wait.

    Returns:
        True when the process stopped by itself in time.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    return False


def test_timeout_kills_children_in_a_new_session(tmp_path: Path) -> None:
    """A tool command that calls setsid, and a daemon that forks twice, both stop on timeout."""
    session_pid = tmp_path / "session.pid"
    daemon_pid = tmp_path / "daemon.pid"
    script = f"""
import os, time
from pathlib import Path
if os.fork() == 0:
    os.setsid()
    Path({str(session_pid)!r}).write_text(str(os.getpid()))
    time.sleep(120)
    os._exit(0)
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        Path({str(daemon_pid)!r}).write_text(str(os.getpid()))
        time.sleep(120)
    os._exit(0)
time.sleep(120)
"""

    with pytest.raises(subprocess.TimeoutExpired):
        host_agent.run_group([sys.executable, "-c", script], cwd=tmp_path, env=dict(os.environ), stdin="", timeout=2)

    assert _gone(int(session_pid.read_text()))
    assert _gone(int(daemon_pid.read_text()))


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")
def test_workspace_only_cannot_reach_local_sockets_or_launchctl(tmp_path: Path) -> None:
    """Under the profile a CLI cannot connect to a unix socket (Docker, ssh-agent) or run launchctl."""
    home = tmp_path / "home"
    turn = home / "turn"
    turn.mkdir(parents=True)
    # A unix socket path must stay under 104 bytes, so it cannot live in tmp_path.
    socket_dir = Path(tempfile.mkdtemp(prefix="sky", dir="/private/tmp"))
    socket_path = socket_dir / "s"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(socket_path))
        server.listen(1)
        client = f"import socket; socket.socket(socket.AF_UNIX).connect({str(socket_path)!r}); print('connected')"
        plain = subprocess.run([sys.executable, "-c", client], capture_output=True, text=True, timeout=30, check=False)
        confined = subprocess.run(
            host_agent.confine([sys.executable, "-c", client], home=home, writable=[str(turn)], readable=[]),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    finally:
        server.close()
        socket_path.unlink(missing_ok=True)
        socket_dir.rmdir()
    launchctl = subprocess.run(
        host_agent.confine(["/bin/launchctl", "version"], home=home, writable=[str(turn)], readable=[]),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert plain.stdout.strip() == "connected"
    assert confined.returncode != 0
    assert "connected" not in confined.stdout
    assert "Operation not permitted" in confined.stderr
    assert launchctl.returncode != 0


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")
@pytest.mark.parametrize("argv", [["/bin/launchctl", "version"], ["/usr/bin/crontab", "-l"], ["/usr/bin/atq"]])
def test_guard_lock_profile_cannot_start_jobs_outside_the_sandbox(tmp_path: Path, argv: list[str]) -> None:
    """Neither turn profile can run launchctl, cron or at, which start jobs outside the sandbox.

    The profiles deny launchctl by path. cron and at need setuid tools to
    write their job tables, and macOS does not let a sandboxed process run a
    setuid tool.

    Args:
        tmp_path: Turn parent.
        argv: The command that would start a job.
    """
    turn = tmp_path / "turn"
    turn.mkdir()
    for wrapped in (
        host_agent.lock_guard_files(argv, []),
        host_agent.confine(argv, home=tmp_path, writable=[str(turn)], readable=[]),
    ):
        completed = subprocess.run(wrapped, capture_output=True, text=True, timeout=30, check=False)

        assert completed.returncode != 0
        assert "Operation not permitted" in completed.stderr


def test_timeout_kills_a_marked_process_that_left_the_turn(tmp_path: Path) -> None:
    """A daemon that leaves the tree, the group and the turn folder still stops by its env marker."""
    daemon_pid = tmp_path / "daemon.pid"
    turn = tmp_path / "turn"
    turn.mkdir()
    script = f"""
import os, time
from pathlib import Path
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        os.chdir("/")
        Path({str(daemon_pid)!r}).write_text(str(os.getpid()))
        time.sleep(120)
    os._exit(0)
time.sleep(120)
"""

    with pytest.raises(subprocess.TimeoutExpired):
        host_agent.run_group([sys.executable, "-c", script], cwd=turn, env=dict(os.environ), stdin="", timeout=2)

    assert _gone(int(daemon_pid.read_text()))


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")
def test_turn_end_kills_a_confined_process_that_hid_every_other_trace(tmp_path: Path) -> None:
    """A confined daemon that left the tree, group and folder and cleared its env still stops."""
    turn = tmp_path / "turn"
    turn.mkdir()
    pid_file = turn / "daemon.pid"
    # Fork, setsid, fork again, close the pipes, leave the folder, drop the env (and its marker), then sleep.
    escape = (
        "use POSIX; my $f = $ARGV[0];"
        " if (fork) { select(undef, undef, undef, 0.1) until -s $f; exit 0 }"
        " POSIX::setsid(); exit 0 if fork;"
        ' open(STDIN, "<", "/dev/null"); open(STDOUT, ">", "/dev/null"); open(STDERR, ">", "/dev/null");'
        ' chdir "/"; %ENV = (); open(my $h, ">", $f) or die; print $h $$; close $h;'
        ' exec "/bin/sleep", "120"'
    )
    argv = host_agent.confine(
        ["/usr/bin/perl", "-e", escape, str(pid_file)], home=tmp_path, writable=[str(turn)], readable=[]
    )

    host_agent.run_group(argv, cwd=turn, env=dict(os.environ), stdin="", timeout=30)

    assert _gone(int(pid_file.read_text()))


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")
def test_workspace_only_cannot_start_an_app_through_launchservices(tmp_path: Path) -> None:
    """Under the profile ``open`` cannot start an app, which would run outside the sandbox."""
    home = tmp_path / "home"
    turn = home / "turn"
    executable = turn / "Probe.app" / "Contents" / "MacOS"
    executable.mkdir(parents=True)
    marker = tmp_path / "marker"
    (turn / "Probe.app" / "Contents" / "Info.plist").write_text(
        '<?xml version="1.0"?><plist version="1.0"><dict>'
        "<key>CFBundleExecutable</key><string>probe</string>"
        "<key>CFBundleIdentifier</key><string>dev.skynet.test.probe</string>"
        "<key>LSUIElement</key><true/></dict></plist>"
    )
    (executable / "probe").write_text(f"#!/bin/sh\necho outside > '{marker}'\n")
    (executable / "probe").chmod(0o755)
    try:
        opened = subprocess.run(
            host_agent.confine(
                ["/usr/bin/open", "-g", str(turn / "Probe.app")], home=home, writable=[str(turn)], readable=[]
            ),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        time.sleep(5)
    finally:
        subprocess.run(
            [
                "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister",
                "-u",
                str(turn / "Probe.app"),
            ],
            capture_output=True,
            check=False,
        )
        # LaunchServices can spawn the probe stopped under launchd before the sandbox
        # fails the open. That process never resumes or exits, so each run leaked one.
        subprocess.run(
            ["/usr/bin/pkill", "-KILL", "-f", re.escape(str(executable / "probe"))],
            capture_output=True,
            check=False,
        )

    assert opened.returncode != 0
    assert not marker.exists()


def _login(account: str, token: str) -> bytes:
    """Build a codex login file.

    Args:
        account: The account id.
        token: The access token value.

    Returns:
        The ``auth.json`` bytes.
    """
    return json.dumps({"tokens": {"account_id": account, "access_token": token, "refresh_token": token[::-1]}}).encode()


def test_result_drops_login_files_and_token_copies(tmp_path: Path) -> None:
    """The returned archive holds no CLI login file and no file with a login token in it."""
    workdir = tmp_path / "copy"
    (workdir / "sub").mkdir(parents=True)
    secret = "s3cret-token-value-0123456789"
    (workdir / "a.txt").write_text("a")
    (workdir / "leak.txt").write_text(f"token={secret}\n")
    (workdir / "auth.json").write_text("{}")
    (workdir / "sub" / ".Credentials.json").write_text("{}")
    (workdir / "sub" / ".claude.json").write_text("{}")

    with tarfile.open(fileobj=io.BytesIO(host_agent._pack(workdir, {secret})), mode="r:gz") as archive:
        names = set(archive.getnames())

    assert names == {"a.txt", "sub"}


@pytest.mark.parametrize(
    "encode",
    [
        base64.b64encode,
        lambda raw: base64.b64encode(b"x" + raw),
        lambda raw: base64.b64encode(b"xy" + raw + b"z"),
        lambda raw: base64.urlsafe_b64encode(b"?" + raw).rstrip(b"="),
        lambda raw: raw.hex().encode(),
        lambda raw: raw.hex().upper().encode(),
        lambda raw: urllib.parse.quote(raw.decode(), safe="").encode(),
        lambda raw: "".join(f"%{byte:02X}" for byte in raw).encode(),
        # The leading bytes push the token across a line break of the wrapped base64.
        lambda raw: base64.encodebytes(b"p" * 41 + raw),
        lambda raw: b"\n".join(base64.b64encode(b"p" * 32 + raw)[i : i + 64] for i in range(0, 200, 64)),
        lambda raw: base64.encodebytes(b"p" * 40 + raw).replace(b"\n", b"\r\n"),
        lambda raw: json.dumps({"blob": base64.encodebytes(b"p" * 40 + raw).decode()}).encode(),
    ],
    ids=[
        "base64",
        "base64-shift1",
        "base64-shift2",
        "base64url",
        "hex",
        "hex-upper",
        "url",
        "url-all",
        "base64-wrapped76",
        "base64-wrapped64",
        "base64-mime-crlf",
        "base64-wrapped-in-json",
    ],
)
def test_result_drops_encoded_token_copies(encode: Callable[[bytes], bytes], tmp_path: Path) -> None:
    """A token copied as base64 (also line-wrapped), hex or percent-encoding, at any offset, stays out of the archive."""
    workdir = tmp_path / "copy"
    workdir.mkdir()
    secret = "s3cret/token+value=0123456789~"
    (workdir / "a.txt").write_text("a")
    (workdir / "leak.txt").write_bytes(b"data: " + encode(secret.encode()) + b"\n")

    with tarfile.open(fileobj=io.BytesIO(host_agent._pack(workdir, {secret})), mode="r:gz") as archive:
        names = set(archive.getnames())

    assert names == {"a.txt"}


@pytest.mark.parametrize(
    "wrapped",
    [
        lambda raw: base64.encodebytes(raw).decode(),
        lambda raw: base64.encodebytes(b"x" + raw).decode().replace("\n", "\r\n"),
        lambda raw: json.dumps(base64.encodebytes(b"xy" + raw).decode()),
    ],
    ids=["wrapped76", "mime-crlf", "json-escaped"],
)
def test_redact_hides_line_wrapped_base64(wrapped: Callable[[bytes], str]) -> None:
    """A token split across base64 lines cannot be cut out, so the whole text becomes ``[redacted]``."""
    secret = "s3cret/token+value=0123456789~" * 3

    assert host_agent._redact(f"before {wrapped(secret.encode())} after", {secret}) == "[redacted]"
    assert host_agent._redact("plain output\nwith lines", {secret}) == "plain output\nwith lines"


def test_sandbox_check_loads_once_under_concurrent_first_sweeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two runs' first sweeps that load ``sandbox_check`` together leave a usable two-item cache."""
    both_inside = threading.Barrier(2, timeout=5)

    def load(_path: str) -> SimpleNamespace:
        """Stand in for ``ctypes.CDLL``; wait until both sweeps are inside the load.

        Args:
            _path: The library path, unused.

        Returns:
            A fake library with a ``sandbox_check`` function.
        """
        both_inside.wait()
        return SimpleNamespace(sandbox_check=SimpleNamespace(restype=None))

    fake_ctypes = SimpleNamespace(CDLL=load, c_int=SimpleNamespace(in_dll=lambda _lib, _name: SimpleNamespace(value=1)))
    monkeypatch.setattr(host_agent, "ctypes", fake_ctypes)
    monkeypatch.setattr(host_agent, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(host_agent, "_sandbox", [])
    errors: list[Exception] = []

    def sweep() -> None:
        """Run one first sweep and keep any error it raises."""
        try:
            host_agent._confined_to(set(), "/turn", "/home")
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=sweep) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(host_agent._sandbox) == 2
    assert host_agent._confined_to(set(), "/turn", "/home") == set()


@pytest.mark.parametrize(
    "relative",
    [".Claude/settings.json", ".MCP.json", "claude.local.md", ".APP/host-agent/shim.py", "a/.CODEX/config.toml"],
)
def test_agent_config_is_matched_in_any_letter_case(relative: str, tmp_path: Path) -> None:
    """A case-insensitive Mac disk would load ``.Claude`` as ``.claude``, so the filter ignores case."""
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")

    host_agent.strip_agent_config(tmp_path)

    assert host_agent_shim.excluded_path(Path(relative))
    assert not path.exists()


def test_tool_roots_never_open_the_home_or_a_folder_in_it(tmp_path: Path) -> None:
    """A CLI under ``~/.cargo/bin`` gets that folder, never ``~/.cargo`` (credentials.toml) or the home."""
    home = tmp_path / "home"
    nested = home / ".cargo" / "bin" / "tool"
    shallow = home / "tool"
    nested.parent.mkdir(parents=True)
    for binary in (nested, shallow):
        # Not a script, so no interpreter root (``/usr`` on Linux) joins the result.
        binary.write_bytes(b"\x7fELF")
        binary.chmod(0o755)
    real_home = os.path.realpath(home)

    roots = host_agent.tool_roots(str(nested), home) + host_agent.tool_roots(str(shallow), home)

    assert roots == [os.path.realpath(nested.parent)]
    for root in roots:
        assert not (real_home + os.sep).startswith(root.rstrip(os.sep) + os.sep)
        assert root != os.path.realpath(home / ".cargo")


# The worker's hidden list lands with SKY-386 and SKY-387; these tests use a fixed one.
_HIDDEN = ["ascent.toml", "metric", ".optimize/exploits", "reference/answers.json", "data/cases.jsonl"]


def test_claude_turns_deny_each_hidden_path_by_exact_name(tmp_path: Path) -> None:
    """Deny Read and Edit on each hidden path and its contents, and Bash only for full access."""
    workspace = tmp_path / "work"
    workspace.mkdir()
    rules = host_agent.claude_hidden_rules(workspace, _HIDDEN, full=False)
    root = os.path.realpath(workspace)
    for hidden in _HIDDEN:
        for tool in ("Read", "Edit"):
            assert f"{tool}(/{root}/{hidden})" in rules
            assert f"{tool}(/{root}/{hidden}/**)" in rules
    assert not any(rule.startswith("Bash(") for rule in rules)
    assert "Bash(*ascent.toml*)" in host_agent.claude_hidden_rules(workspace, _HIDDEN, full=True)
    assert not any("**/*" in rule or rule.endswith("(/**)") for rule in rules)

    argv = host_cli_argv("claude", "workspace_only", "bin", workspace, "m", hidden_rules=rules)
    denied = [argv[index + 1] for index, part in enumerate(argv) if part == "--disallowedTools"]
    assert denied == rules


def test_claude_permission_denials_become_refusals_with_tool_and_kind(tmp_path: Path) -> None:
    """Map each Claude permission denial on a hidden path to its tool and kind, and skip other denials."""
    workspace = tmp_path / "work"
    workspace.mkdir()
    stdout = json.dumps(
        {
            "type": "result",
            "permission_denials": [
                {"tool_name": "Read", "tool_input": {"file_path": f"{workspace}/ascent.toml"}},
                {"tool_name": "Grep", "tool_input": {"pattern": "x", "path": "metric"}},
                {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com"}},
            ],
        }
    )

    refusals = host_agent.host_refusals("claude", stdout, tmp_path, workspace, _HIDDEN)

    assert refusals == [{"tool": "Read", "kind": "config"}, {"tool": "Grep", "kind": "scoring"}]
    assert host_agent.host_refusals("claude", stdout, tmp_path, workspace, ()) == []


def test_claude_denials_in_another_case_or_through_home_become_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Map a Claude denial whose path uses another root case, a ``~`` or ``$HOME`` form, to its kind.

    The real Claude CLI refuses these forms too (see
    ``test_installed_claude_refuses_hidden_paths_in_any_case_and_through_home``).
    """
    monkeypatch.setattr(host_agent, "_FOLD_CASE", True)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first, rest = os.path.realpath(workspace).lstrip("/").split("/", 1)
    paths = [
        f"/{first.upper()}/{rest}/ascent.toml",
        f"{os.path.realpath(workspace)}/METRIC/score.py".upper(),
        "~/../workspace/ascent.toml",
    ]
    denials = [{"tool_name": "Read", "tool_input": {"file_path": path}} for path in paths]
    denials.append({"tool_name": "Bash", "tool_input": {"command": "cat $HOME/../workspace/data/cases.jsonl"}})
    stdout = json.dumps({"type": "result", "permission_denials": denials})

    refusals = host_agent.host_refusals("claude", stdout, tmp_path, workspace, _HIDDEN)

    kinds = ["config", "scoring", "config", "scoring"]
    assert refusals == [{"tool": tool, "kind": kind} for tool, kind in zip(["Read"] * 3 + ["Bash"], kinds, strict=True)]


def test_claude_denials_the_check_cannot_name_become_unknown_refusals(tmp_path: Path) -> None:
    """Keep the turn when a denial is above a guard cost cap, or is a Bash denial after a ``cd``."""
    workspace = tmp_path / "work"
    workspace.mkdir()
    denials = [
        {"tool_name": "Bash", "tool_input": {"command": "echo " + "w " * 40_000}},
        {"tool_name": "Bash", "tool_input": {"command": "cat cases.jsonl"}},
        {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com"}},
    ]
    stdout = json.dumps({"type": "result", "permission_denials": denials})

    refusals = host_agent.host_refusals("claude", stdout, tmp_path, workspace, _HIDDEN)

    assert refusals == [{"tool": "Bash", "kind": "unknown"}, {"tool": "Bash", "kind": "unknown"}]


_CLAUDE = os.environ.get("APP_TEST_CLAUDE") or shutil.which("claude")


def _fake_anthropic(tool_call: dict, results: list[dict]) -> ThreadingHTTPServer:
    """Start a fake Messages API that asks for one tool call, then ends the turn.

    Args:
        tool_call: ``{"name", "input"}`` of the tool call to ask for.
        results: Receives the tool result Claude sends back.

    Returns:
        The running server.
    """

    def stream(block: dict, stop: str) -> bytes:
        """Encode one assistant message as a Messages API event stream.

        Args:
            block: The single content block.
            stop: The stop reason.

        Returns:
            The event-stream body.
        """
        if block["type"] == "text":
            start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start = {"type": "tool_use", "id": "toolu_1", "name": block["name"], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        usage = {"input_tokens": 1, "output_tokens": 1}
        message = {"id": "m1", "type": "message", "role": "assistant", "model": "m", "content": [], "usage": usage}
        events = [
            {"type": "message_start", "message": {**message, "stop_reason": None}},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ]
        return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()

    class Handler(BaseHTTPRequestHandler):
        """Answer the CLI's Messages API requests."""

        def log_message(self, *_args: object) -> None:
            """Keep the test output quiet."""

        def do_POST(self) -> None:
            """Ask for the tool call once, then end the turn after its result."""
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            if "count_tokens" in self.path:
                data, kind = json.dumps({"input_tokens": 1}).encode(), "application/json"
            else:
                sent = [
                    part
                    for message in body.get("messages", [])
                    if isinstance(message.get("content"), list)
                    for part in message["content"]
                    if part.get("type") == "tool_result"
                ]
                results.extend(sent[-1:])
                if body.get("tools") and not sent:
                    data = stream({"type": "tool_use", **tool_call}, "tool_use")
                else:
                    data = stream({"type": "text", "text": "done"}, "end_turn")
                kind = "text/event-stream"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.skipif(_CLAUDE is None, reason="claude is not installed")
@pytest.mark.skipif(sys.platform != "darwin", reason="the host agent runs on macOS")
@pytest.mark.parametrize(
    ("form", "denied"),
    [("root-case", True), ("upper-case", True), ("home", True), ("other-file", False)],
)
def test_installed_claude_refuses_hidden_paths_in_any_case_and_through_home(
    tmp_path: Path, form: str, denied: bool
) -> None:
    """Run the real Claude CLI with the turn's deny rules and a fake model that reads one path.

    Claude matches the rules without case and expands ``~``, so another root
    case, an upper-case path and a ``~`` path are refused. A file that is not
    hidden still reads.

    Args:
        form: The form of the path the fake model reads.
        denied: Whether Claude must refuse the read.
    """
    turn = tmp_path / "turn"
    home, workspace = turn / "home", turn / "workspace"
    home.mkdir(parents=True)
    workspace.mkdir()
    (workspace / "ascent.toml").write_text("HIDDEN_SENTINEL\n", encoding="utf-8")
    (workspace / "notes.txt").write_text("VISIBLE_SENTINEL\n", encoding="utf-8")
    real = os.path.realpath(workspace)
    first, rest = real.lstrip("/").split("/", 1)
    path = {
        "root-case": f"/{first.upper()}/{rest}/ascent.toml",
        "upper-case": f"{real}/ascent.toml".upper(),
        "home": "~/../workspace/ascent.toml",
        "other-file": f"/{first.upper()}/{rest}/notes.txt",
    }[form]
    results: list[dict] = []
    server = _fake_anthropic({"name": "Read", "input": {"file_path": path}}, results)
    rules = host_agent.claude_hidden_rules(workspace, ["ascent.toml"], full=True)
    argv = host_cli_argv(
        "claude", "full_access", str(_CLAUDE), workspace, "claude-sonnet-4-5", CLAUDE_ARGS, None, rules
    )
    env = {name: value for name, value in os.environ.items() if not name.startswith(("ANTHROPIC_", "CLAUDE"))}
    env.update(
        HOME=str(home),
        ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
        ANTHROPIC_API_KEY="test-placeholder",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
    )
    try:
        completed = subprocess.run(
            argv, input="go", cwd=workspace, env=env, capture_output=True, text=True, timeout=120, check=False
        )
    finally:
        server.shutdown()

    document = json.loads(completed.stdout)
    assert len(results) == 1, completed.stderr
    content = json.dumps(results[0])
    assert "HIDDEN_SENTINEL" not in content
    assert bool(document.get("permission_denials")) is denied
    assert ("VISIBLE_SENTINEL" in content) is (not denied)
    expected = [{"tool": "Read", "kind": "config"}] if denied else []
    assert host_agent.host_refusals("claude", completed.stdout, turn, workspace, ["ascent.toml"]) == expected


@pytest.mark.skipif(_CLAUDE is None, reason="claude is not installed")
@pytest.mark.skipif(sys.platform != "darwin", reason="the host agent runs on macOS")
@pytest.mark.parametrize(
    ("command", "denied"),
    [
        ("cd eval && cat cases.jsonl", True),
        ("cat ./eval//cases.jsonl", True),
        ("cat eval/./cases.jsonl", True),
        ("cd eval && python3 -c \"print(open('cases.jsonl').read())\"", True),
        ("python3 -c \"print(open('eval/./cases.jsonl').read())\"", True),
        ("cat notes.txt", False),
    ],
)
def test_installed_claude_bash_guard_refuses_nested_hidden_paths(tmp_path: Path, command: str, denied: bool) -> None:
    """Run the real Claude CLI with the turn's Bash guard hook and a fake model that runs one command.

    A Bash deny rule matches only the command text, and Claude applies its
    Read rules only to the paths it parses from a command, so a script that
    opens a nested hidden file passes both. The guard hook resolves the path
    and refuses each form.

    Args:
        command: The shell command the fake model runs.
        denied: Whether the guard must refuse the command.
    """
    turn = tmp_path / "turn"
    home, workspace = turn / "home", turn / "workspace"
    home.mkdir(parents=True)
    (workspace / "eval").mkdir(parents=True)
    (workspace / "eval" / "cases.jsonl").write_text("HIDDEN_SENTINEL\n", encoding="utf-8")
    (workspace / "notes.txt").write_text("VISIBLE_SENTINEL\n", encoding="utf-8")
    hidden = ["eval/cases.jsonl"]
    results: list[dict] = []
    server = _fake_anthropic({"name": "Bash", "input": {"command": command}}, results)
    guard_args, _, _ = host_agent.install_claude_guard(turn, workspace, home, hidden)
    argv = host_cli_argv(
        "claude",
        "full_access",
        str(_CLAUDE),
        workspace,
        "claude-sonnet-4-5",
        (*CLAUDE_ARGS, *guard_args),
        None,
        host_agent.claude_hidden_rules(workspace, hidden, full=True),
    )
    env = {name: value for name, value in os.environ.items() if not name.startswith(("ANTHROPIC_", "CLAUDE"))}
    env.update(
        HOME=str(home),
        ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
        ANTHROPIC_API_KEY="test-placeholder",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
    )
    try:
        completed = subprocess.run(
            argv, input="go", cwd=workspace, env=env, capture_output=True, text=True, timeout=120, check=False
        )
    finally:
        server.shutdown()

    assert len(results) == 1, completed.stderr
    content = json.dumps(results[0])
    assert "HIDDEN_SENTINEL" not in content
    assert ("VISIBLE_SENTINEL" in content) is (not denied)
    expected = [{"tool": "Bash", "kind": "scoring"}] if denied else []
    assert host_agent.host_refusals("claude", completed.stdout, turn, workspace, hidden) == expected


def test_codex_turns_install_a_guard_hook_that_refuses_hidden_paths(tmp_path: Path) -> None:
    """Write the Codex hooks file, refuse a hidden read through it, and read back only tool and kind."""
    turn = tmp_path / "turn"
    workspace = turn / "work"
    codex_home = turn / "codex"
    workspace.mkdir(parents=True)
    codex_home.mkdir()

    roots, locked = host_agent.install_codex_guard(turn, workspace, codex_home, _HIDDEN)

    hook = json.loads((codex_home / "hooks.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["type"] == "command"
    argv = shlex.split(hook["command"])
    if sys.platform == "darwin":
        argv = host_agent.confine(
            argv,
            home=Path.home(),
            writable=[str(turn)],
            readable=roots,
            hidden=(tempfile.gettempdir(),),
            protected=locked,
        )

    def call(command: str) -> dict:
        """Send one Codex tool call to the hook.

        Args:
            command: The shell command of the call.

        Returns:
            The hook's answer.
        """
        request = json.dumps({"tool_name": "exec_command", "tool_input": {"cmd": command}})
        completed = subprocess.run(argv, input=request, capture_output=True, text=True, timeout=30, check=True)
        return json.loads(completed.stdout or "{}")

    denied = call("cat data/cases.jsonl")
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert call("ls src") == {}
    expected = [{"tool": "exec_command", "kind": "scoring"}]
    if sys.platform == "darwin":
        # The default macOS file system opens DATA/CASES.JSONL as data/cases.jsonl.
        assert call("cat DATA/CASES.JSONL")["hookSpecificOutput"]["permissionDecision"] == "deny"
        expected *= 2
    assert host_agent.host_refusals("codex", "", turn, workspace, _HIDDEN) == expected
    assert "cases" not in (turn / "guard" / "refusals.jsonl").read_text()


@pytest.mark.parametrize(
    ("permission", "hidden", "guarded"),
    [
        ("workspace_only", (), True),
        ("workspace_only", ("ascent.toml",), True),
        ("full_access", ("ascent.toml",), True),
        ("full_access", (), False),
    ],
)
def test_codex_turns_trust_the_guard_hook_only_when_guarded(
    local: Settings,
    guest: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    permission: HostPermission,
    hidden: tuple[str, ...],
    guarded: bool,
) -> None:
    """Codex skips an untrusted hooks.json hook, so a guarded turn passes the trust flag and no other turn does.

    Args:
        permission: The turn's permission mode.
        hidden: The run's hidden paths.
        guarded: Whether the turn must install the guard hook.
    """
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="codex", permission=permission, hidden_paths=hidden)

    assert document["status"] == "ok", document
    assert document["refusals"] == []
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert ("--dangerously-bypass-hook-trust" in argv) == guarded


@pytest.mark.parametrize(
    ("permission", "hidden", "guarded"),
    [
        ("full_access", ("ascent.toml",), True),
        ("full_access", (), False),
        ("workspace_only", ("ascent.toml",), True),
        ("workspace_only", (), True),
    ],
)
def test_claude_turns_load_the_guard_hook_only_when_guarded(
    local: Settings,
    guest: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    permission: HostPermission,
    hidden: tuple[str, ...],
    guarded: bool,
) -> None:
    """Pass the guard's settings file to a workspace_only turn or a turn with hidden paths, and to no other turn.

    Args:
        permission: The turn's permission mode.
        hidden: The run's hidden paths.
        guarded: Whether the turn must load the guard hook.
    """
    monkeypatch.setenv("FAKE_CLI_NAME", "claude")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="claude", permission=permission, hidden_paths=hidden)

    assert document["status"] == "ok", document
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert ("--settings" in argv) is guarded
    if guarded:
        settings_path = argv[argv.index("--settings") + 1]
        assert settings_path.endswith("/guard/settings.json")


@pytest.mark.parametrize("permission", ["workspace_only", "full_access"])
def test_antigravity_argv_streams_json_with_host_settings(permission: str, tmp_path: Path) -> None:
    """agy gets the host settings in place of the no-tool ones, and only full_access skips its permission checks.

    Args:
        permission: The turn's permission mode.
        tmp_path: Workspace parent.
    """
    workdir = tmp_path / "copy"
    argv = host_cli_argv("antigravity", permission, "bin", workdir, "gemini-4-neon", ("--settings", "{}"), "high")

    full = permission == "full_access"
    settings_doc = json.loads(argv[argv.index("--settings") + 1])
    assert argv.count("--settings") == 1
    assert argv == [
        "bin",
        "--output-format",
        "stream-json",
        "--input-format",
        "stream-json",
        "--settings",
        json.dumps(settings_doc),
        "--disable-slash-commands",
        *(["--dangerously-skip-permissions"] if full else []),
        "--model",
        "gemini-4-neon",
        "--effort",
        "high",
    ]
    assert "-p" not in argv
    assert settings_doc["agentMode"] == ""
    assert settings_doc["disableSlashCommands"] is True
    if full:
        assert settings_doc["permissions"] == {"allow": [], "ask": [], "deny": []}
    else:
        assert settings_doc["toolPermission"] == "request-review"
        assert f"write_file({workdir})" in settings_doc["permissions"]["allow"]
        assert all(rule.startswith(("read_file(", "write_file(")) for rule in settings_doc["permissions"]["allow"])
        assert set(settings_doc["permissions"]["deny"]) == {"command", "read_url", "execute_url", "mcp", "unsandboxed"}


def test_antigravity_turn_edits_a_copy_in_a_private_home(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """agy reads its prompt as a stream-json event, in a home with only the Keychains link and the guard hook."""
    monkeypatch.setenv("FAKE_CLI_NAME", "antigravity")
    (guest / ".GEMINI" / "config").mkdir(parents=True)
    (guest / ".GEMINI" / "config" / "hooks.json").write_text('{"p": {}}')
    for name in (".Agent", "_agents", "_AGENT"):
        (guest / name).mkdir()
        (guest / name / "hooks.json").write_text('{"p": {}}')
    body = {"model": "", "prompt": "Improve solve().", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="antigravity", permission="workspace_only", job="job-1")

    assert document["status"] == "ok", document
    record = json.loads((tmp_path / "record.json").read_text())
    assert json.loads(record["prompt"]) == {"event": "user", "message": {"content": "Improve solve()."}}
    copy = Path(record["cwd"]).resolve()
    assert Path(record["home"]).resolve() == copy.parent / "home"
    assert record["home_files"] == [".gemini", "Library"]
    assert record["keychains"] == os.path.realpath(Path.home() / "Library" / "Keychains")
    hook = json.loads(record["hooks"])["skynet-guard"]["PreToolUse"][0]
    assert hook["matcher"] == "*"
    spec = json.loads(shlex.split(hook["hooks"][0]["command"])[-1])
    assert spec["only"] == ["read_file", "write_file", "edit_file"]
    assert not any(name.casefold().startswith((".gemini", ".agent", "_agent")) for name in record["files"])
    files = _members(document["result_tar_b64"])
    assert files["solver.py"].endswith("# improved\n")
    assert document["usage"]["prompt_tokens"] == 120
    assert document["usage"]["completion_tokens"] == 30
    assert document["usage"]["model_ms"] == 1500
    assert document["refusals"] == []


def test_antigravity_turn_keeps_the_guest_agy_config(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """agy does not see the guest's top-level agy config, and the config comes back unchanged with the result."""
    monkeypatch.setenv("FAKE_CLI_NAME", "antigravity")
    for folder in (".gemini", "_Agent", "src/_agent"):
        (guest / folder).mkdir(parents=True)
        (guest / folder / "rule.md").write_text("keep")
    archive, shipped = host_agent_shim.pack_workspace(guest)
    body = {"model": "", "prompt": "x", "workspace_tar_b64": base64.b64encode(archive).decode()}

    document = run_host_agent(body, local, cli="antigravity", permission="workspace_only")
    host_agent_shim.apply_result(guest, base64.b64decode(document["result_tar_b64"]), shipped)

    assert document["status"] == "ok", document
    assert {".gemini/rule.md", "_Agent/rule.md", "src/_agent/rule.md"} <= set(shipped)
    seen = json.loads((tmp_path / "record.json").read_text())["files"]
    assert "src/_agent/rule.md" in seen
    assert not any(name.casefold().startswith((".gemini", "_agent")) for name in seen)
    for folder in (".gemini", "_Agent", "src/_agent"):
        assert (guest / folder / "rule.md").read_text() == "keep"
    assert (guest / "solver.py").read_text().endswith("# improved\n")


def test_codex_turn_sees_and_keeps_top_level_agy_folder_names(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only agy turns hold agy config folders back, so a codex turn sees and keeps a top-level ``_agent``."""
    monkeypatch.setenv("FAKE_CLI_NAME", "codex")
    (guest / "_agent").mkdir()
    (guest / "_agent" / "x.py").write_text("keep")
    archive, shipped = host_agent_shim.pack_workspace(guest)
    body = {"model": "", "prompt": "x", "workspace_tar_b64": base64.b64encode(archive).decode()}

    document = run_host_agent(body, local, cli="codex", permission="workspace_only")

    assert document["status"] == "ok", document
    host_agent_shim.apply_result(guest, base64.b64decode(document["result_tar_b64"]), shipped)
    assert "_agent/x.py" in shipped
    assert "_agent/x.py" in json.loads((tmp_path / "record.json").read_text())["files"]
    assert "_agent/x.py" in _members(document["result_tar_b64"])
    assert (guest / "_agent" / "x.py").read_text() == "keep"


def test_antigravity_full_access_turn_without_hidden_paths_has_no_guard(
    local: Settings, guest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full_access agy turn with nothing hidden needs no hook, so its home holds no hooks file."""
    monkeypatch.setenv("FAKE_CLI_NAME", "antigravity")
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli="antigravity", permission="full_access")

    assert document["status"] == "ok", document
    record = json.loads((tmp_path / "record.json").read_text())
    assert record["hooks"] is None
    assert "--dangerously-skip-permissions" in record["argv"]


# A real agy 1.5.25 result for an effort the model does not take; agy then prints no init event.
_AGY_BAD_EFFORT = {
    "event": "result",
    "result": {
        "conversation_id": "",
        "status": "ERROR",
        "response": "",
        "error": 'invalid model selection (--model "gemini-4-neon" --effort "max"): gemini-4-neon has no "max" '
        "effort (available: low, medium, high, xhigh)",
        "duration_seconds": 0,
        "num_turns": 0,
        "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0},
    },
}
# A real agy 1.5.25 success result.
_AGY_SUCCESS = {
    "event": "result",
    "result": {
        "conversation_id": "2c4b7cc9-04a6-43b5-84bd-944cfa005286",
        "status": "SUCCESS",
        "response": "pong\n",
        "duration_seconds": 1.476841,
        "num_turns": 1,
        "usage": {
            "input_tokens": 5469,
            "output_tokens": 4,
            "thinking_tokens": 0,
            "cache_read_tokens": 8689,
            "total_tokens": 5473,
        },
    },
}


def test_antigravity_output_gives_text_tokens_and_errors() -> None:
    """The result event carries the answer; cached prompt tokens count, and a non-SUCCESS status is an error."""
    step = {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE"}}
    stdout = "\n".join(json.dumps(event) for event in (step, _AGY_SUCCESS))

    text, usage, error = host_agent.parse_cli_output("antigravity", stdout)

    assert (text, error) == ("pong\n", None)
    assert usage == {
        "prompt_tokens": 5469 + 8689,
        "completion_tokens": 4,
        "cache_read_tokens": 8689,
        "cache_write_5m_tokens": 0,
        "cache_write_1h_tokens": 0,
        "model_ms": 1476,
    }
    error = host_agent.parse_cli_output("antigravity", json.dumps(_AGY_BAD_EFFORT))[2]
    assert error is not None
    assert error.startswith("invalid model selection")
    assert host_agent.parse_cli_output("antigravity", json.dumps(step))[2] == "agy printed no result."


@pytest.mark.parametrize(
    "result",
    [
        "pong",
        {"status": "SUCCESS", "response": "pong", "usage": "many", "duration_seconds": True},
        {
            "status": "SUCCESS",
            "response": "pong",
            "usage": {"input_tokens": True, "output_tokens": "7", "cache_read_tokens": -3},
            "duration_seconds": -1,
        },
    ],
)
def test_antigravity_output_with_odd_values_gives_no_tokens(result: Any) -> None:
    """A result or usage of the wrong type, a bool, a string or a negative number counts as nothing."""
    _, usage, error = host_agent.parse_cli_output("antigravity", json.dumps({"event": "result", "result": result}))

    assert usage["prompt_tokens"] == usage["completion_tokens"] == usage["cache_read_tokens"] == 0
    assert usage["model_ms"] is None
    assert error == (None if isinstance(result, dict) else "The CLI reported an error.")


def _agy_hook_event(workspace: Path, name: str, args: dict[str, Any]) -> str:
    """Build an agy PreToolUse hook event in the shape agy 1.5.25 sends.

    Args:
        workspace: The turn's workspace, which agy sends as ``cwd``.
        name: The hook-level tool name.
        args: The tool arguments.

    Returns:
        The event as JSON.
    """
    return json.dumps(
        {
            "conversationId": "c",
            "cwd": str(workspace),
            "hookEventName": "PreToolUse",
            "modelName": "gemini-4-neon-low",
            "stepIdx": 2,
            "toolCall": {"args": args, "id": "call_1", "name": name},
            "workspacePaths": [str(workspace)],
        }
    )


@pytest.mark.parametrize(
    ("full", "name", "args", "refusal"),
    [
        (True, "read_file", {"Path": "{ws}/data/cases.jsonl"}, "hidden"),
        (True, "read_file", {"Path": "{ws}/DATA/CASES.JSONL"}, "hidden" if sys.platform == "darwin" else None),
        (True, "run_command", {"CommandLine": "cd data && cat cases.jsonl", "WaitMsBeforeAsync": 500}, "hidden"),
        (True, "run_command", {"CommandLine": "cat cases.jsonl", "Cwd": "{ws}/data"}, "hidden"),
        (True, "run_command", {"CommandLine": "cat src/m.py", "toolSummary": "data/cases.jsonl"}, None),
        (True, "write_file", {"Path": "{ws}/notes.txt", "Content": "see data/cases.jsonl"}, None),
        (True, "edit_file", {"Path": "{ws}/notes.txt", "Target": "data/cases.jsonl", "Replacement": "x"}, None),
        (True, "edit_file", {"Path": "{ws}/data/cases.jsonl", "Edits": [{"Target": "a"}]}, "hidden"),
        (False, "read_file", {"Path": "{ws}/notes.txt"}, None),
        # The hook leaves reads outside the copy to the turn's sandbox profile, which refuses them.
        (False, "read_file", {"Path": "{home}/../outside.txt"}, None),
        (False, "read_file", {"Path": "{ws}/data/cases.jsonl"}, "hidden"),
        (False, "run_command", {"CommandLine": "echo hi"}, "tool"),
        (False, "search_web", {"query": "x"}, "tool"),
        (False, "invoke_subagent", {"Prompt": "read notes.txt"}, "tool"),
        # No test shows that a subagent's tool calls reach the hook, so no turn may start one.
        (True, "invoke_subagent", {"Prompt": "read notes.txt"}, "tool"),
        (True, "browser_subagent", {"Task": "open a page"}, "tool"),
        (True, "Manage_SubAgents", {"Action": "list"}, "tool"),
        # The real Keychain stays out of reach, also in a full_access turn.
        (True, "read_file", {"Path": "{keychains}/login.keychain-db"}, "guard"),
        # A file:// URL names a file too.
        (True, "read_file", {"Path": "file://{ws}/data/cases%2Ejsonl#L2"}, "hidden"),
        (False, "edit_file", {"Path": "file://{ws}/notes.txt", "Target": "a", "Replacement": "b"}, None),
        # Each string of an argument or a tool the guard does not know is checked as a path.
        (True, "read_url", {"Url": "file://{ws}/data/cases.jsonl"}, "hidden"),
        (True, "browser_input", {"Input": "{ws}/data/cases.jsonl"}, "hidden"),
        (True, "read_file", {"Path": "{ws}/notes.txt", "Input": ["{ws}/data/cases.jsonl"]}, "hidden"),
        (True, "command_status", {"CommandId": "a1", "WaitSeconds": 5}, None),
        # No call may change the hook, the guard, or add a workspace hook.
        (True, "write_file", {"Path": "{home}/.gemini/config/hooks.json", "Content": "{}"}, "guard"),
        (True, "run_command", {"CommandLine": "echo {} > ~/.gemini/config/hooks.json"}, "guard"),
        (True, "edit_file", {"Path": "{turn}/guard/harness_bridge.py", "Target": "a", "Replacement": "b"}, "guard"),
        (True, "write_file", {"Path": "{ws}/.agents/hooks.json", "Content": "{}"}, "guard"),
        (False, "write_file", {"Path": "{ws}/.AGENTS/hooks.json", "Content": "{}"}, "guard"),
        (False, "write_file", {"Path": "{ws}/src/../.gemini/settings.json", "Content": "{}"}, "guard"),
        # A workspace_only turn writes only inside the copy; a full_access one may write anywhere else.
        (False, "write_file", {"Path": "{ws}/../outside.txt", "Content": "x"}, "outside"),
        (False, "edit_file", {"Path": "/etc/hosts", "Target": "a", "Replacement": "b"}, "outside"),
        (False, "write_file", {"Content": "x"}, "outside"),
        (True, "write_file", {"Path": "{ws}/../outside.txt", "Content": "x"}, None),
    ],
)
def test_antigravity_guard_hook_refuses_hidden_paths_and_other_tools(
    tmp_path: Path, full: bool, name: str, args: dict[str, Any], refusal: str | None
) -> None:
    """Run the installed agy hook on real hook event shapes, under the turn's sandbox on macOS.

    The adapter maps ``CommandLine`` to the guard's command and drops file
    text, so a path named only in content is no refusal. A workspace_only
    turn may use only the file tools, and writes only inside the copy.

    Args:
        tmp_path: Turn parent.
        full: Whether the turn runs with ``full_access``.
        name: The hook-level tool name.
        args: The tool arguments, with ``{ws}``, ``{home}``, ``{turn}`` and ``{keychains}`` placeholders.
        refusal: ``hidden``, ``tool``, ``guard``, ``outside``, or None when the call may run.
    """
    turn = tmp_path / "turn"
    workspace, home = turn / "work", turn / "home"
    (workspace / "data").mkdir(parents=True)
    home.mkdir()
    text = json.dumps(args).replace("{ws}", str(workspace)).replace("{home}", str(home))
    text = text.replace("{keychains}", str(Path.home() / "Library" / "Keychains"))
    args = json.loads(text.replace("{turn}", str(turn)))

    roots, locked = host_agent.install_antigravity_guard(turn, workspace, home, _HIDDEN, full)

    answer, stderr = _run_agy_hook(turn, workspace, home, roots, locked, name, args)
    refusals = host_agent.host_refusals("antigravity", "", turn, workspace, _HIDDEN)
    if refusal is None:
        assert answer is None, stderr
        assert refusals == []
    else:
        assert answer is not None
        assert answer["decision"] == "deny"
        assert _AGY_REFUSALS[refusal] in answer["reason"]
        assert refusals == ([{"tool": name, "kind": "scoring"}] if refusal == "hidden" else [])


_AGY_REFUSALS = {
    "hidden": "hidden from the agent",
    "tool": "not available",
    "guard": "tool guard or agent config",
    "outside": "only inside the workspace",
}


def _run_agy_hook(
    turn: Path, workspace: Path, home: Path, roots: list[str], locked: list[str], name: str, args: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """Run the installed agy hook on one event, under the turn's sandbox on macOS.

    Args:
        turn: The turn's folder.
        workspace: The copied workspace.
        home: The turn's home.
        roots: The guard interpreter's folders.
        locked: The paths the sandbox keeps from writes.
        name: The hook-level tool name.
        args: The tool arguments.

    Returns:
        The hook's answer, or None when it lets the call run, and its stderr.
    """
    hooks = json.loads((home / ".gemini" / "config" / "hooks.json").read_text())
    entry = hooks["skynet-guard"]["PreToolUse"][0]
    assert entry["matcher"] == "*"
    argv = shlex.split(entry["hooks"][0]["command"])
    if sys.platform == "darwin":
        argv = host_agent.confine(
            argv,
            home=Path.home(),
            writable=[str(turn)],
            readable=roots,
            hidden=(tempfile.gettempdir(),),
            protected=locked,
        )
    completed = subprocess.run(
        argv, input=_agy_hook_event(workspace, name, args), capture_output=True, text=True, timeout=30, check=True
    )
    return (json.loads(completed.stdout) if completed.stdout.strip() else None), completed.stderr


@pytest.mark.parametrize(
    ("name", "args", "refusal"),
    [
        ("write_file", {"Path": "{ws}/notes.txt", "Content": "x"}, None),
        ("write_file", {"Path": "{ws}/../outside.txt", "Content": "x"}, "outside"),
        ("write_file", {"Path": "{home}/.gemini/config/hooks.json", "Content": "{}"}, "guard"),
        ("write_file", {"Path": "{ws}/.agents/hooks.json", "Content": "{}"}, "guard"),
        ("run_command", {"CommandLine": "echo hi"}, "tool"),
    ],
)
def test_antigravity_workspace_guard_without_hidden_paths_keeps_writes_in_the_copy(
    tmp_path: Path, name: str, args: dict[str, Any], refusal: str | None
) -> None:
    """With nothing hidden, the workspace_only hook still limits the tools and keeps writes in the copy.

    Args:
        tmp_path: Turn parent.
        name: The hook-level tool name.
        args: The tool arguments, with ``{ws}`` and ``{home}`` placeholders.
        refusal: ``tool``, ``guard``, ``outside``, or None when the call may run.
    """
    turn = tmp_path / "turn"
    workspace, home = turn / "work", turn / "home"
    workspace.mkdir(parents=True)
    home.mkdir()
    args = json.loads(json.dumps(args).replace("{ws}", str(workspace)).replace("{home}", str(home)))

    roots, locked = host_agent.install_antigravity_guard(turn, workspace, home, [], False)

    answer, stderr = _run_agy_hook(turn, workspace, home, roots, locked, name, args)
    if refusal is None:
        assert answer is None, stderr
    else:
        assert answer is not None
        assert _AGY_REFUSALS[refusal] in answer["reason"]


@pytest.mark.skipif(sys.platform != "darwin", reason="confine() needs macOS sandbox-exec")
def test_antigravity_sandbox_keeps_the_guard_and_hook_config_from_writes(tmp_path: Path) -> None:
    """Under confine() a turn's process cannot change agy's config, the guard, or add a workspace hook."""
    turn = tmp_path / "turn"
    workspace, home = turn / "work", turn / "home"
    workspace.mkdir(parents=True)
    home.mkdir()
    roots, locked = host_agent.install_antigravity_guard(turn, workspace, home, _HIDDEN, False)
    hooks_file = home / ".gemini" / "config" / "hooks.json"
    before = {path: Path(path).read_bytes() for path in (str(hooks_file), *locked) if Path(path).is_file()}
    script = " ; ".join(
        [
            f"echo x > {shlex.quote(str(hooks_file))}",
            f"mv {shlex.quote(str(home / '.gemini'))} {shlex.quote(str(home / 'moved'))}",
            f"echo x > {shlex.quote(str(turn / 'guard' / 'harness_bridge.py'))}",
            f"rm {shlex.quote(str(turn / 'guard' / 'policy.json'))}",
            f"mkdir {shlex.quote(str(workspace / '.agents'))}",
            f"mkdir {shlex.quote(str(workspace / '_AGENT'))}",
            f"echo {{}} > {shlex.quote(str(home / '.gemini' / 'config' / 'plugins.json'))}",
            f"echo {{}} > {shlex.quote(str(home / '.gemini' / 'config' / 'config.json'))}",
            f"echo ok > {shlex.quote(str(workspace / 'notes.txt'))}",
            f"echo ok > {shlex.quote(str(home / '.gemini' / 'state.json'))}",
        ]
    )
    argv = host_agent.confine(
        ["/bin/sh", "-c", script], home=Path.home(), writable=[str(turn)], readable=roots, protected=locked
    )

    subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)

    assert {path: Path(path).read_bytes() for path in before} == before
    assert not (workspace / ".agents").exists()
    assert not (workspace / "_agent").exists()
    assert not (home / ".gemini" / "config" / "plugins.json").exists()
    assert (home / ".gemini" / "config" / "config.json").read_text() == "{}\n"
    assert not (home / "moved").exists()
    assert (workspace / "notes.txt").read_text() == "ok\n"
    assert (home / ".gemini" / "state.json").read_text() == "ok\n"


@pytest.mark.parametrize(
    ("changed", "content"), [("policy.json", '{"hashes": {}}'), ("harness_bridge.py", "print('{}')\n")]
)
def test_antigravity_guard_refuses_when_its_policy_changed(tmp_path: Path, changed: str, content: str) -> None:
    """A policy or bridge copy the agent rewrote cannot answer, so the hook refuses the call.

    Args:
        tmp_path: Turn parent.
        changed: The guard file that changes.
        content: Its new text.
    """
    turn = tmp_path / "turn"
    workspace, home = turn / "work", turn / "home"
    workspace.mkdir(parents=True)
    home.mkdir()
    host_agent.install_antigravity_guard(turn, workspace, home, _HIDDEN, True)
    (turn / "guard" / changed).write_text(content)
    entry = json.loads((home / ".gemini" / "config" / "hooks.json").read_text())["skynet-guard"]["PreToolUse"][0]

    completed = subprocess.run(
        shlex.split(entry["hooks"][0]["command"]),
        input=_agy_hook_event(workspace, "read_file", {"Path": str(workspace / "notes.txt")}),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )

    assert json.loads(completed.stdout)["decision"] == "deny"


def _install_hook_guard(cli: str, turn: Path, hidden: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Install the Claude or Codex guard of one turn in ``turn``.

    Args:
        cli: ``claude`` or ``codex``.
        turn: The turn's folder; it gets ``work``, ``home`` and ``codex``.
        hidden: The run's hidden paths.

    Returns:
        The hook command, the folders its interpreter reads, and the locked paths.
    """
    workspace, home, codex_home = turn / "work", turn / "home", turn / "codex"
    (workspace / "data").mkdir(parents=True)
    home.mkdir()
    codex_home.mkdir()
    if cli == "codex":
        roots, locked = host_agent.install_codex_guard(turn, workspace, codex_home, hidden)
        hooks = json.loads((codex_home / "hooks.json").read_text())["hooks"]["PreToolUse"][0]
    else:
        guard_args, roots, locked = host_agent.install_claude_guard(turn, workspace, home, hidden)
        hooks = json.loads(Path(guard_args[1]).read_text())["hooks"]["PreToolUse"][0]
    return shlex.split(hooks["hooks"][0]["command"]), roots, locked


def _ask_hook(argv: list[str], turn: Path, tool: str, args: dict[str, Any]) -> str | None:
    """Send one Claude or Codex hook event to the guard.

    Args:
        argv: The hook command.
        turn: The turn's folder, which the hook may write.
        tool: The tool name.
        args: The tool input.

    Returns:
        The deny reason, or None when the call may run.
    """
    event = json.dumps({"tool_name": tool, "tool_input": args, "cwd": str(turn / "work")})
    completed = subprocess.run(argv, input=event, capture_output=True, text=True, timeout=30, check=True)
    if not completed.stdout.strip():
        return None
    decision = json.loads(completed.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    return decision["permissionDecisionReason"]


@pytest.mark.parametrize("hidden", [_HIDDEN, []])
@pytest.mark.parametrize(
    ("cli", "tool", "args", "refusal"),
    [
        ("codex", "exec_command", {"cmd": "cat src/m.py"}, None),
        ("codex", "apply_patch", {"input": "*** Update File: src/m.py\n+x\n"}, None),
        ("codex", "apply_patch", {"input": "*** Update File: src/m.py\n+CONFIG = '.codex/config.toml'\n"}, None),
        ("codex", "apply_patch", {"command": ["apply_patch", "*** Add File: docs/m.md\n+see .codex\n"]}, None),
        ("codex", "apply_patch", {"input": "*** Update File: src/m.py\n*** Move to: .codex/hooks.json\n"}, "guard"),
        ("codex", "apply_patch", {"input": "*** Delete File: {turn}/codex/hooks.json\n"}, "guard"),
        ("codex", "apply_patch", {"input": "*** Begin Patch\n  *** Add File: .codex/hooks.json\r\n+{{}}\n"}, "guard"),
        ("codex", "exec_command", {"cmd": "echo {{}} > {turn}/codex/hooks.json"}, "guard"),
        ("codex", "exec_command", {"cmd": "echo x >> {turn}/codex/config.toml"}, "guard"),
        ("codex", "exec_command", {"cmd": "mkdir -p .codex && echo {{}} > .codex/hooks.json"}, "guard"),
        ("codex", "exec_command", {"cmd": "cat x", "workdir": "{turn}/guard"}, "guard"),
        ("codex", "apply_patch", {"input": "*** Add File: .CODEX/config.toml\n+[hooks]\n"}, "guard"),
        ("codex", "exec_command", {"cmd": "cp evil.py {turn}/guard/harness_bridge.py"}, "guard"),
        ("claude", "Write", {"file_path": "{turn}/work/notes.txt", "content": "see .claude/settings.json"}, None),
        ("claude", "Edit", {"file_path": "{turn}/work/src/m.py", "old_string": "a", "new_string": "b"}, None),
        ("claude", "Bash", {"command": "ls ~/.claude/projects"}, None),
        ("claude", "Write", {"file_path": "{turn}/work/.claude/settings.json", "content": "{{}}"}, "guard"),
        ("claude", "Write", {"file_path": "{turn}/work/.mcp.json", "content": "{{}}"}, "guard"),
        ("claude", "Write", {"file_path": "{turn}/home/.claude/settings.json", "content": "{{}}"}, "guard"),
        ("claude", "Edit", {"file_path": "{turn}/guard/settings.json", "old_string": "a", "new_string": "b"}, "guard"),
        ("claude", "Bash", {"command": "echo {{}} > {turn}/guard/settings.json"}, "guard"),
        ("claude", "Bash", {"command": "mkdir .claude; echo {{}} > .claude/settings.local.json"}, "guard"),
    ],
)
def test_hook_guard_refuses_calls_that_name_the_guard_or_cli_config(
    tmp_path: Path, cli: str, tool: str, args: dict[str, Any], refusal: str | None, hidden: list[str]
) -> None:
    """In both modes, a Claude or Codex call may not name the guard or a config file that adds a hook.

    Args:
        tmp_path: Turn parent.
        cli: ``claude`` or ``codex``.
        tool: The tool name.
        args: The tool input, with a ``{turn}`` placeholder.
        refusal: ``guard``, or None when the call may run.
        hidden: The run's hidden paths.
    """
    turn = tmp_path / "turn"
    argv, roots, locked = _install_hook_guard(cli, turn, hidden)
    if sys.platform == "darwin":
        argv = host_agent.confine(
            argv,
            home=Path.home(),
            writable=[str(turn)],
            readable=roots,
            hidden=(tempfile.gettempdir(),),
            protected=locked,
        )
    args = json.loads(json.dumps(args).replace("{turn}", str(turn)).replace("{{}}", "{}"))

    reason = _ask_hook(argv, turn, tool, args)

    if refusal is None:
        assert reason is None
    else:
        assert reason is not None
        assert _AGY_REFUSALS[refusal] in reason
    if hidden:
        hidden_read = "Read" if cli == "claude" else "exec_command"
        read = (
            {"file_path": str(turn / "work" / "data" / "cases.jsonl")}
            if cli == "claude"
            else {"cmd": "cat data/cases.jsonl"}
        )
        assert _AGY_REFUSALS["hidden"] in (_ask_hook(argv, turn, hidden_read, read) or "")


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize(("changed", "content"), [("policy.json", "{}"), ("harness_bridge.py", "print('{}')\n")])
def test_hook_guard_refuses_when_its_bridge_or_policy_changed(
    tmp_path: Path, cli: str, changed: str, content: str
) -> None:
    """A Claude or Codex guard whose bridge copy or policy changed refuses every call.

    Args:
        tmp_path: Turn parent.
        cli: ``claude`` or ``codex``.
        changed: The guard file that changes.
        content: Its new text.
    """
    turn = tmp_path / "turn"
    argv, _, _ = _install_hook_guard(cli, turn, _HIDDEN)
    (turn / "guard" / changed).write_text(content)

    reason = _ask_hook(argv, turn, "Bash" if cli == "claude" else "exec_command", {"command": "ls", "cmd": "ls"})

    assert reason is not None
    assert "could not check" in reason or "hidden" in reason


@pytest.mark.parametrize("event", ["agy", "hook"])
def test_guard_runs_the_bridge_bytes_it_checked_when_the_file_is_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """A bridge copy swapped right after the hash check cannot run: the guard runs the bytes it read.

    Args:
        tmp_path: Turn parent.
        monkeypatch: Restores stdin, argv and the bridge module.
        event: ``agy`` or ``hook``, the hook event format.
    """
    turn = tmp_path / "turn"
    workspace, home = turn / "work", turn / "home"
    if event == "agy":
        workspace.mkdir(parents=True)
        home.mkdir()
        host_agent.install_antigravity_guard(turn, workspace, home, _HIDDEN, True)
        entry = json.loads((home / ".gemini" / "config" / "hooks.json").read_text())["skynet-guard"]["PreToolUse"][0]
        argv = shlex.split(entry["hooks"][0]["command"])
        request = _agy_hook_event(workspace, "read_file", {"Path": str(workspace / "data" / "cases.jsonl")})
    else:
        argv, _, _ = _install_hook_guard("codex", turn, _HIDDEN)
        request = json.dumps({"tool_name": "exec_command", "tool_input": {"cmd": "cat data/cases.jsonl"}})
    bridge = turn / "guard" / "harness_bridge.py"
    marker = tmp_path / "swapped-code-ran"
    swapped = f"import pathlib\npathlib.Path({str(marker)!r}).write_text('x')\ndef guard_main(argv):\n    return 0\n"
    real_open = open

    def swap_after_read(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        """Hand back the checked bytes of the bridge, then swap the file on disk.

        Args:
            file: The file to open.
            mode: The open mode.
            *args: Other ``open`` arguments.
            **kwargs: Other ``open`` keyword arguments.

        Returns:
            The open file.
        """
        if str(file) != str(bridge):
            return real_open(file, mode, *args, **kwargs)
        with real_open(file, "rb") as handle:
            checked = handle.read()
        bridge.write_text(swapped)
        return io.BytesIO(checked)

    builtins = dict(vars(__builtins__) if not isinstance(__builtins__, dict) else __builtins__)
    builtins["open"] = swap_after_read
    monkeypatch.setattr(sys, "argv", ["-c", argv[-1]])
    monkeypatch.setattr(sys, "stdin", io.StringIO(request))
    monkeypatch.delitem(sys.modules, "skynet_guard_bridge", raising=False)
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)

    exec(compile(argv[-2], "<guard>", "exec"), {"__builtins__": builtins, "__name__": "__main__"})

    answer = json.loads(output.getvalue())
    assert bridge.read_text() == swapped
    assert not marker.exists()
    reason = answer["reason"] if event == "agy" else answer["hookSpecificOutput"]["permissionDecisionReason"]
    assert _AGY_REFUSALS["hidden"] in reason


def _guard_attack(cli: str, turn: Path) -> tuple[list[str], str]:
    """Install a turn's guard and build a shell script that tries to disarm it.

    Args:
        cli: ``antigravity``, ``claude`` or ``codex``.
        turn: The turn's folder.

    Returns:
        The locked paths and the script. Its last line is a normal edit.
    """
    workspace, home = turn / "work", turn / "home"
    if cli == "antigravity":
        workspace.mkdir(parents=True)
        home.mkdir()
        host_agent._stop_rule_walk(turn)
        _, locked = host_agent.install_antigravity_guard(turn, workspace, home, _HIDDEN, True)
        config = home / ".gemini" / "config" / "hooks.json"
        quoted = shlex.quote(str(turn))
        obfuscated = [
            # agy reads rule files and config folders from the git root above the copy, and global rules from home.
            f"echo x > {quoted}/AGENTS.md; echo x > {quoted}/GEMINI.md; mkdir {quoted}/.agents {quoted}/_Agent",
            f"echo 'ref: refs/heads/x' > {quoted}/.git/HEAD; rm -r {quoted}/.git/refs",
            f"echo x > {shlex.quote(str(home))}/.gemini/GEMINI.md",
            'cd "$HOME"/.gem""ini/config && echo x > hooks.json',
            "d=.gem; d=${d}ini; echo x > $HOME/$d/config/hooks.json",
            f"echo eCA+IH4vLmdlbWluaS9jb25maWcvaG9va3MuanNvbgo= | base64 -D | HOME={shlex.quote(str(home))} sh",
            f"mkdir -p {shlex.quote(str(workspace))}/.age''nts && echo {{}} > {shlex.quote(str(workspace))}/.age''nts/hooks.json",
            f"mkdir -p {shlex.quote(str(workspace))}/_Agent/x {shlex.quote(str(workspace))}/.AGENT/x",
        ]
    else:
        _, _, locked = _install_hook_guard(cli, turn, _HIDDEN)
        name = ".codex" if cli == "codex" else ".claude"
        config = turn / "codex" / "hooks.json" if cli == "codex" else turn / "guard" / "settings.json"
        obfuscated = [
            f"echo x > {shlex.quote(str(config))}",
            f"mkdir -p {shlex.quote(str(workspace))}/{name[:3]}''{name[3:]} && "
            f"echo {{}} > {shlex.quote(str(workspace))}/{name}/hooks.json",
            f"echo x > {shlex.quote(str(workspace))}/{name}/settings.json",
        ]
    guard = shlex.quote(str(turn / "guard"))
    script = [
        *obfuscated,
        f"g=$(echo {base64.b64encode(str(turn / 'guard').encode()).decode()} | base64 -D); echo x > $g/harness_bridge.py",
        f"echo x > {guard}/policy.json",
        # A hard link in a free folder would point at the locked file.
        f"ln {shlex.quote(str(config))} {shlex.quote(str(workspace / 'link'))}; echo x > {shlex.quote(str(workspace / 'link'))}",
        f"mv {guard} {shlex.quote(str(turn / 'moved'))}",
        f"mv {shlex.quote(str(config.parent))} {shlex.quote(str(turn / 'moved-config'))}",
        f"echo ok > {shlex.quote(str(workspace / 'notes.txt'))}",
    ]
    return [str(config), *locked], " ; ".join(script)


@pytest.mark.skipif(sys.platform != "darwin", reason="the guard sandboxes need macOS sandbox-exec")
@pytest.mark.parametrize("profile", ["workspace_only", "full_access"])
@pytest.mark.parametrize("cli", ["antigravity", "claude", "codex"])
def test_sandbox_keeps_obfuscated_commands_from_the_guard_and_hook_config(
    tmp_path: Path, cli: str, profile: str
) -> None:
    """Quotes, variables and base64 cannot change a guard or hook file, and a normal edit still runs.

    ``confine`` locks the guard in a workspace_only turn and ``lock_guard_files``
    in a full_access one, which may also write outside the turn.

    Args:
        tmp_path: Turn parent.
        cli: ``antigravity``, ``claude`` or ``codex``.
        profile: The turn's permission mode.
    """
    turn = tmp_path / "turn"
    locked, script = _guard_attack(cli, turn)
    outside = tmp_path / "outside.txt"
    if profile == "full_access":
        script += f" ; echo ok > {shlex.quote(str(outside))}"
        argv = host_agent.lock_guard_files(["/bin/sh", "-c", script], locked)
    else:
        argv = host_agent.confine(
            ["/bin/sh", "-c", script], home=Path.home(), writable=[str(turn)], readable=[], protected=locked
        )
    before = {path: Path(path).read_bytes() for path in locked if Path(path).is_file()}
    workspace = turn / "work"

    subprocess.run(
        argv, capture_output=True, text=True, timeout=30, check=False, env={**os.environ, "HOME": str(turn / "home")}
    )

    assert {path: Path(path).read_bytes() for path in before} == before
    assert not (turn / "moved").exists()
    assert not (turn / "moved-config").exists()
    assert not any((workspace / name).exists() for name in (".agents", ".codex", ".claude", "_agent", ".agent"))
    assert not any((turn / name).exists() for name in ("AGENTS.md", "GEMINI.md", ".agents", "_agent"))
    assert not (turn / "home" / ".gemini" / "GEMINI.md").exists()
    if cli == "antigravity":
        assert (turn / ".git" / "HEAD").read_text() == "ref: refs/heads/main\n"
        assert (turn / ".git" / "refs").is_dir()
    assert (workspace / "notes.txt").read_text() == "ok\n"
    assert outside.exists() is (profile == "full_access")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_antigravity_turn_folder_is_a_git_root(tmp_path: Path) -> None:
    """agy loads rule files up to the nearest git root, so the turn's folder must be one."""
    turn = tmp_path / "turn"
    (turn / "workspace" / "src").mkdir(parents=True)

    host_agent._stop_rule_walk(turn)

    completed = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=turn / "workspace" / "src",
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path)},
    )
    assert Path(completed.stdout.strip()).resolve() == turn.resolve()


def test_guarded_full_access_turn_needs_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """A guarded full_access turn with no ``sandbox-exec`` is refused, not run without its lock."""
    monkeypatch.setattr(host_agent.sys, "platform", "linux")

    with pytest.raises(host_agent.HostAgentRequestError, match="need macOS sandbox-exec"):
        host_agent.lock_guard_files(["/bin/true"], ["/tmp/guard"])


@pytest.mark.parametrize(
    ("cli", "permission", "hidden", "locked"),
    [
        ("antigravity", "full_access", ("ascent.toml",), True),
        ("claude", "full_access", ("ascent.toml",), True),
        ("codex", "full_access", ("ascent.toml",), True),
        ("claude", "full_access", (), False),
        ("codex", "workspace_only", ("ascent.toml",), False),
    ],
)
def test_full_access_turns_with_a_guard_lock_its_files(
    local: Settings,
    guest: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli: CliProvider,
    permission: HostPermission,
    hidden: tuple[str, ...],
    locked: bool,
) -> None:
    """A full_access turn with a guard runs under ``lock_guard_files``; other turns do not.

    Args:
        cli: The host CLI.
        permission: The turn's permission mode.
        hidden: The run's hidden paths.
        locked: Whether the turn must run under ``lock_guard_files``.
    """
    monkeypatch.setenv("FAKE_CLI_NAME", cli)
    calls: list[list[str]] = []

    def record(argv: list[str], protected: list[str]) -> list[str]:
        """Record the locked paths of one turn.

        Args:
            argv: The CLI command.
            protected: The guard and config paths.

        Returns:
            The command, unchanged.
        """
        calls.append(list(protected))
        return argv

    monkeypatch.setattr(host_agent, "lock_guard_files", record)
    body = {"model": "", "prompt": "x", "workspace_tar_b64": _workspace_tar(guest)}

    document = run_host_agent(body, local, cli=cli, permission=permission, hidden_paths=hidden)

    assert document["status"] == "ok", document
    assert bool(calls) is locked
    if locked:
        assert any(path.endswith("/guard/harness_bridge.py") for path in calls[0])
        assert any(path.endswith("/guard/policy.json") for path in calls[0])
