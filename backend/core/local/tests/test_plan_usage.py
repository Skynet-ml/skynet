"""Tests of the plan usage that a CLI reports itself, with fake programs and invented data."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.local import plan_usage, provider_usage
from core.local.chat_providers.provider_choices import OWN_PLAN_AGENT_IDS

RESET = "2027-01-31T00:00:00+00:00"
SECRET = "secret-of-the-user"
ACP_IDS = ("kiro", "acp:glm-acp-agent", "acp:mistral-vibe")
# A fake ACP agent: it logs each message, and first asks the client something with the id of the client's request.
AGENT = """
import json, sys
if "whoami" in sys.argv:
    print(ANSWERS.get("whoami", "{}"))
    sys.exit("whoami" in ANSWERS)
print("a notice before the protocol")
for line in sys.stdin:
    message = json.loads(line)
    with open(LOG, "a") as log:
        log.write(line)
    if "method" not in message:
        continue
    print(json.dumps({"id": message["id"], "method": "client/ask", "params": {}}), flush=True)
    answer = ANSWERS.get(message["method"], {"error": {"code": -32601, "message": "no"}})
    print(json.dumps({"id": message["id"], **answer}), flush=True)
"""


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give each test an empty home, no installed CLI and no saved key."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    # The Kilo reader looks for a sign-in file here first.
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(plan_usage, "find_cli", lambda _name: None)
    monkeypatch.setattr(plan_usage, "cli_argv", lambda program: [sys.executable, str(program)])
    monkeypatch.setattr(plan_usage.cli_settings, "own_program", lambda _id: None)
    monkeypatch.setattr(plan_usage.cli_settings, "user_env", lambda _id: {})
    monkeypatch.setattr(plan_usage.cli_settings, "keys_env", lambda _id: {"FAKE_KEY": SECRET})
    monkeypatch.setattr(plan_usage.acp_registry, "default_catalog", lambda: None)
    provider_usage.clear_cache()
    return folder


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Return a function that installs a Python script as the program of every provider."""

    def _install(script: str) -> Path:
        """Write the script, and let each lookup find it."""
        program = tmp_path / "cli.py"
        program.write_text(script)
        catalog = SimpleNamespace(
            target="test", agent=lambda agent_id: {"id": agent_id}, installed_command=lambda _agent: program
        )
        distribution = {"kind": "npx", "args": ["--acp"], "env": {"DIST": "1"}}
        monkeypatch.setattr(plan_usage, "find_cli", lambda _name: str(program))
        monkeypatch.setattr(plan_usage.acp_registry, "default_catalog", lambda: catalog)
        monkeypatch.setattr(plan_usage.acp_registry, "resolve_distribution", lambda _agent, _target: distribution)
        return program

    return _install


@pytest.fixture
def agent(tmp_path: Path, install: Any) -> Any:
    """Return a function that installs a fake ACP agent and returns the log of what it gets."""

    def _agent(answers: dict[str, Any]) -> Path:
        """Install an agent with these answers per method."""
        log = tmp_path / "acp.log"
        install(f"ANSWERS = {answers!r}\nLOG = {str(log)!r}\n{AGENT}")
        return log

    return _agent


def _read(provider_id: str) -> dict[str, Any]:
    """Read one provider the way the Usage tab does."""
    read = provider_usage._reader(provider_id)
    assert read is not None
    return read()


def _sent(log: Path) -> list[str]:
    """Return the methods that the agent got, in order."""
    return [message["method"] for message in map(json.loads, log.read_text().splitlines()) if "method" in message]


def _printing(out: str, code: int = 0, *, stream: str = "stdout") -> str:
    """Return a script that prints a text and ends."""
    return f"import sys\nsys.{stream}.write({out!r})\nsys.exit({code})"


def _window(window: str, used: float, resets_at: str | None = RESET) -> dict[str, Any]:
    """Return one window as a quota holds it."""
    return {"window": window, "used_percent": used, "resets_at": resets_at}


def _limit(name: str, used: float, resets_at: str | None = RESET) -> dict[str, Any]:
    """Return one named limit as a quota holds it."""
    return {"name": name, "used_percent": used, "resets_at": resets_at}


def test_dimcode_has_a_plan_of_its_own() -> None:
    """DimCode sells a plan, like the other agents with a reader."""
    assert "dimcode" in OWN_PLAN_AGENT_IDS


@pytest.mark.parametrize("provider_id", sorted(plan_usage.READERS))
def test_a_cli_that_is_not_installed_has_no_usage(provider_id: str) -> None:
    """The read installs nothing."""
    assert _read(provider_id)["status"] == "none"


def test_an_agent_that_only_a_download_would_run_has_no_usage(install: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent in the registry with no installed command is not started."""
    install("raise SystemExit(1)")
    catalog = plan_usage.acp_registry.default_catalog()
    assert catalog is not None
    monkeypatch.setattr(catalog, "installed_command", lambda _agent: None)
    assert _read("acp:kilo")["status"] == "none"


def test_the_program_of_the_user_comes_first(install: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The usage comes from the program that the provider runs."""
    install(_printing('{"balance": 1}'))
    own = tmp_path / "own.py"
    own.write_text(_printing('{"balance": 2}'))
    monkeypatch.setattr(plan_usage.cli_settings, "own_program", lambda _id: str(own))
    assert _read("acp:kilo")["balance"]["amount"] == 2


# --- Commands ---


def test_kilo_shows_its_balance(install: Any) -> None:
    """The profile command gets the provider's environment, and not the arguments of the ACP server."""
    install(
        "import json, os, sys\n"
        "assert sys.argv[1:] == ['profile', '--json'] and os.environ['FAKE_KEY'] and os.environ['DIST'] == '1'\n"
        "print(json.dumps({'balance': 12.5}))"
    )
    quota = _read("acp:kilo")
    assert quota["status"] == "ok"
    assert quota["balance"] == {"amount": 12.5, "unit": "usd", "as_of": None}


@pytest.mark.parametrize(
    ("provider_id", "script", "status"),
    [
        ("acp:kilo", _printing("Not authenticated with Kilo Gateway", 1, stream="stderr"), "reconnect"),
        ("acp:kilo", _printing("Network error", 1), "unavailable"),
        ("acp:kilo", _printing("{}"), "unavailable"),
        ("acp:kilo", _printing("[]"), "unavailable"),
        ("acp:kilo", _printing('{"balance": true}'), "unavailable"),
        ("acp:dimcode", _printing("You are not logged in", 4, stream="stderr"), "reconnect"),
        ("acp:dimcode", _printing("no json"), "unavailable"),
        ("acp:dimcode", _printing("{}"), "unavailable"),
        ("acp:dimcode", _printing('{"credits": null}'), "none"),
        ("acp:amp-acp", _printing("Please log in first", 1), "reconnect"),
        ("acp:amp-acp", _printing("Signed in as dev@example.com\n"), "none"),
        ("acp:amp-acp", _printing("A new format"), "unavailable"),
    ],
)
def test_a_command_that_gives_no_usage(install: Any, provider_id: str, script: str, status: str) -> None:
    """A sign-out, a failure and a new format stay apart, and none gives a number."""
    install(script)
    quota = _read(provider_id)
    assert (quota["status"], quota["windows"], quota["models"]) == (status, [], [])
    assert "balance" not in quota


AMP_TIER = (
    "Signed in as dev@example.com (dev)\n"
    "Amp Mega Tier: agent usage $1,500 of $2,000 remaining, orb usage 30h of 40h a1.small orb hours remaining,"
    " period 2026-12-31 to {end} - https://example.com\n"
    "Individual credits: **$1,234.50** remaining - https://example.com\n"
    "Workspace Acme: $9 remaining\n"
)


@pytest.mark.parametrize(
    ("text", "windows", "models", "balance"),
    [
        (AMP_TIER.format(end="2027-01-31"), [_window("month", 25)], [_limit("Orb monthly", 25)], 1234.5),
        (
            AMP_TIER.format(end="2027-12-31"),
            [],
            [_limit("Mega", 25, "2027-12-31T00:00:00+00:00"), _limit("Orb", 25, "2027-12-31T00:00:00+00:00")],
            1234.5,
        ),
        (
            "Subscription Pro: 60% other usage and 90% orb usage remaining - resets upon renewal in 3 days\n",
            [],
            [_limit("Pro", 40, None), _limit("Orb", 10, None)],
            None,
        ),
        ("Amp Free: 75% remaining today\n", [], [_limit("Amp Free", 25, None)], None),
        ("Amp Free: $4/$10 remaining (replenishes)\n", [], [_limit("Amp Free", 60, None)], None),
        ("Individual credits: $0 remaining\n", [], [], 0),
    ],
)
def test_amp_text(install: Any, text: str, windows: list[Any], models: list[Any], balance: float | None) -> None:
    """Amp prints what is left; the tab shows what is used."""
    install(_printing(text))
    quota = _read("acp:amp-acp")
    assert (quota["status"], quota["windows"], quota["models"]) == ("ok", windows, models)
    assert quota.get("balance") == (None if balance is None else {"amount": balance, "unit": "usd", "as_of": None})


def test_dimcode_windows(install: Any) -> None:
    """The month counts credits and the short windows count tokens; an ended window is left out."""
    soon = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
    past = (soon - timedelta(days=1)).isoformat()
    states: list[dict[str, Any]] = [
        {
            "window_duration_hours": 5,
            "window_token_cap": 200,
            "window_token_used": 50,
            "window_expires_at": f"{soon:%Y-%m-%dT%H:%M:%S}Z",
        },
        {"window_duration_hours": 168, "window_token_cap": 10, "window_token_used": 9, "window_expires_at": past},
        {"window_duration_hours": 24, "window_token_cap": 10, "window_token_used": 9},
    ]
    bucket = {"total_units": 1000, "used_units": 100, "expires_at": RESET, "window_states": states}
    install(_printing(json.dumps({"credits": {"subscription_bucket": bucket}})))
    assert _read("acp:dimcode")["windows"] == [_window("5h", 25, soon.isoformat()), _window("month", 10)]


def test_dimcode_without_a_subscription_shows_its_credits(install: Any) -> None:
    """Bought credits have no limit, so they show as a balance."""
    install(_printing(json.dumps({"credits": {"subscription_bucket": None, "remaining_units": 70}})))
    assert _read("acp:dimcode")["balance"] == {"amount": 70, "unit": "credits", "as_of": None}


def test_a_command_that_never_ends_is_stopped(install: Any, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time limit stops the command and the programs it started."""
    install(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "pathlib.Path('child').write_text(str(child.pid))\n"
        "time.sleep(60)"
    )
    monkeypatch.setattr(plan_usage, "_COMMAND_TIMEOUT_SECONDS", 2.0)
    assert _read("acp:kilo")["status"] == "unavailable"
    _assert_ended(int((home / "child").read_text()))


def _assert_ended(pid: int) -> None:
    """Wait shortly for a process to end."""
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    pytest.fail("The process still runs")


# --- ACP ---


def _agent_answers(methods: dict[str, Any], *, delete: bool = True) -> dict[str, Any]:
    """Return the answers of an agent that can open a session."""
    sessions = {"sessionCapabilities": {"delete": {}}} if delete else {}
    return {
        "initialize": {"result": {"agentCapabilities": sessions}},
        "session/new": {"result": {"sessionId": "s1"}},
        "session/delete": {"result": {}},
        **methods,
    }


KIRO_DATA = {
    "billingCycleReset": RESET,
    "usageBreakdowns": [
        {"displayName": "Credits", "used": 250, "limit": 1000, "hasLimit": True},
        {"displayName": "Extra", "used": 3, "limit": 0, "hasLimit": False},
    ],
}


@pytest.mark.parametrize("provider_id", ["kiro", "acp:kiro"])
def test_kiro_without_a_session(agent: Any, provider_id: str) -> None:
    """A Kiro with the account method needs no session."""
    meta = {"kiro": {"extensionMethods": ["_kiro/account/getUsage"]}}
    log = agent(
        {
            "initialize": {"result": {"agentCapabilities": {"_meta": meta}}},
            "_kiro/account/getUsage": {"result": {"success": True, "data": KIRO_DATA}},
        }
    )
    quota = _read(provider_id)
    assert (quota["status"], quota["windows"], quota["models"]) == ("ok", [_window("month", 25)], [])
    assert _sent(log) == ["initialize", "_kiro/account/getUsage"]


def test_kiro_with_a_session_and_several_limits(agent: Any) -> None:
    """An older Kiro runs its usage command in a session, which the read deletes."""
    rows = [*KIRO_DATA["usageBreakdowns"], {"displayName": "Specs", "used": 1, "limit": 2, "hasLimit": True}]
    answer = {"result": {"success": True, "data": {**KIRO_DATA, "usageBreakdowns": rows}}}
    log = agent(_agent_answers({"_kiro.dev/commands/execute": answer}))
    assert _read("kiro")["models"] == [_limit("Credits monthly", 25), _limit("Specs monthly", 50)]
    assert _sent(log) == ["initialize", "session/new", "_kiro.dev/commands/execute", "session/delete"]


@pytest.mark.parametrize(
    ("whoami", "status"), [('{"account":null}', "reconnect"), ("{}", "unavailable"), ("unknown option", "unavailable")]
)
def test_kiro_starts_no_session_without_a_sign_in(agent: Any, whoami: str, status: str) -> None:
    """The sign-in check comes first, so Kiro cannot open its sign-in."""
    log = agent({"whoami": whoami})
    assert _read("kiro")["status"] == status
    assert not log.exists()


def test_glm_windows(agent: Any) -> None:
    """The GLM read needs no session, and keeps the MCP quota apart from the model quota."""
    rows = [
        {"label": "Model quota", "kind": "session", "usedPercent": 10, "windowDurationMins": 300, "resetsAt": RESET},
        {"label": "Model quota", "kind": "weekly", "usedPercent": 20, "resetsAt": RESET},
        {"label": "MCP tools", "kind": "monthly", "usedPercent": 30, "resetsAt": RESET},
        {"label": "Other", "kind": "other", "usedPercent": 40, "resetsAt": None},
    ]
    log = agent(_agent_answers({"_glm/usage": {"result": {"windows": rows}}}))
    quota = _read("acp:glm-acp-agent")
    assert quota["windows"] == [_window("5h", 10), _window("7d", 20)]
    assert quota["models"] == [_limit("MCP monthly", 30), _limit("Other", 40, None)]
    assert _sent(log) == ["initialize", "_glm/usage"]


@pytest.mark.parametrize("delete", [True, False])
def test_vibe_windows(agent: Any, delete: bool) -> None:
    """The Vibe read deletes only its own session, and only when Vibe can."""
    budget = {
        "usagePercentage": 40,
        "resetAt": RESET,
        "windows": [{"name": "week", "usagePercentage": 15, "resetsAt": RESET}],
    }
    log = agent(_agent_answers({"_account/read": {"result": {"status": "ready", "budget": budget}}}, delete=delete))
    assert _read("acp:mistral-vibe")["windows"] == [_window("7d", 15), _window("month", 40)]
    assert _sent(log) == ["initialize", "session/new", "_account/read", *(["session/delete"] if delete else [])]


@pytest.mark.parametrize(
    ("provider_id", "method", "answer", "status"),
    [
        ("acp:glm-acp-agent", "_glm/usage", {"unavailable": {"reason": "missingCredentials"}}, "reconnect"),
        ("acp:glm-acp-agent", "_glm/usage", {"unavailable": {"reason": "timeout"}}, "unavailable"),
        ("acp:glm-acp-agent", "_glm/usage", {}, "unavailable"),
        ("acp:mistral-vibe", "_account/read", {"status": "missing_key"}, "reconnect"),
        ("acp:mistral-vibe", "_account/read", {"status": "unauthorized"}, "reconnect"),
        ("acp:mistral-vibe", "_account/read", {"status": "unavailable"}, "unavailable"),
        ("acp:mistral-vibe", "_account/read", {"status": "ready", "budget": None}, "none"),
        ("kiro", "_kiro.dev/commands/execute", {"success": False}, "unavailable"),
        ("kiro", "_kiro.dev/commands/execute", {"success": True, "data": {}}, "unavailable"),
    ],
)
def test_an_agent_that_gives_no_usage(
    agent: Any, provider_id: str, method: str, answer: dict[str, Any], status: str
) -> None:
    """A sign-out, a failure and an account with no plan stay apart."""
    agent(_agent_answers({method: {"result": answer}}))
    quota = _read(provider_id)
    assert (quota["status"], quota["windows"], quota["models"]) == (status, [], [])


@pytest.mark.parametrize("provider_id", ACP_IDS)
@pytest.mark.parametrize(("code", "status"), [(-32000, "reconnect"), (-32603, "unavailable")])
def test_an_agent_that_answers_with_an_error(agent: Any, provider_id: str, code: int, status: str) -> None:
    """Only the ACP sign-in error asks for a sign-in."""
    agent({"initialize": {"error": {"code": code, "message": SECRET}}})
    assert _read(provider_id)["status"] == status


@pytest.mark.parametrize("provider_id", ACP_IDS)
def test_an_agent_that_never_answers_is_stopped(
    install: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider_id: str
) -> None:
    """The time limit ends the read and the agent."""
    pid = tmp_path / "pid"
    install(
        "import os, pathlib, sys, time\n"
        "if 'whoami' in sys.argv: sys.exit(0)\n"
        f"pathlib.Path({str(pid)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(60)"
    )
    monkeypatch.setattr(plan_usage, "_ACP_TIMEOUT_SECONDS", 2.0)
    assert _read(provider_id)["status"] == "unavailable"
    _assert_ended(int(pid.read_text()))


def test_the_log_holds_no_output_of_the_cli(install: Any, agent: Any, caplog: pytest.LogCaptureFixture) -> None:
    """A failed read logs its kind only."""
    caplog.set_level(logging.DEBUG)
    install(_printing(f"{SECRET} dev@example.com", 1, stream="stderr"))
    assert _read("acp:kilo")["status"] == "unavailable"
    agent({"initialize": {"error": {"code": 1, "message": SECRET}}})
    assert _read("acp:glm-acp-agent")["status"] == "unavailable"
    assert "acp:kilo" in caplog.text
    assert SECRET not in caplog.text
    assert "dev@example.com" not in caplog.text


# --- Junie ---


def _junie_event(left: Any, unit: str, ended: int = 1_800_000_000_000) -> str:
    """Return one finished task as Junie logs it."""
    quota = {"type": "a.b.TaskQuotaSnapshot.JetBrains", "balanceLeft": left, "balanceUnit": unit}
    return json.dumps({"completion": {"quota": quota, "endedAtMs": ended}})


def _junie_sessions(home: Path, sessions: dict[str, list[str]]) -> None:
    """Write Junie's session files; a later session is newer."""
    folder = home / ".junie" / "sessions"
    folder.mkdir(parents=True)
    index = [json.dumps({"sessionId": name, "updatedAt": place}) for place, name in enumerate(sessions)]
    (folder / "index.jsonl").write_text("\n".join([*index, "{half a li"]))
    for name, lines in sessions.items():
        (folder / name).mkdir(exist_ok=True)
        (folder / name / "events.jsonl").write_text("\n".join(lines))


@pytest.mark.parametrize(
    ("left", "unit", "expected"), [(1_250_000, "CREDITS", (12.5, "credits")), (7.25, "USD", (7.25, "usd"))]
)
def test_junie_shows_the_balance_of_its_last_task(home: Path, left: float, unit: str, expected: Any) -> None:
    """The newest session with a balance wins, and in it the last task."""
    last = [_junie_event(1, unit), _junie_event(left, unit), '{"TaskQuotaSnapshot.JetBrains": half']
    _junie_sessions(home, {"old": [_junie_event(5, unit)], "new": last, "empty": ['{"started": 1}']})
    quota = _read("acp:junie")
    assert quota["status"] == "ok"
    assert quota["balance"] == {
        "amount": expected[0],
        "unit": expected[1],
        "as_of": datetime.fromtimestamp(1_800_000_000, UTC).isoformat(),
    }


@pytest.mark.parametrize("event", [_junie_event(5, "TOKENS"), _junie_event("many", "USD"), '{"completion": 1}'])
def test_junie_without_a_known_balance_shows_none(home: Path, event: str) -> None:
    """An unknown unit gives no number."""
    _junie_sessions(home, {"one": [event]})
    assert _read("acp:junie")["status"] == "none"


def test_junie_reads_only_its_sessions_folder(home: Path) -> None:
    """A session id with a path does not lead out of the folder."""
    _junie_sessions(home, {"../outside": [_junie_event(5, "USD")]})
    assert _read("acp:junie")["status"] == "none"


def test_a_number_that_is_too_large_is_an_unreadable_answer() -> None:
    """JSON allows ``1e999``, which is infinite, and no whole number holds that."""
    assert plan_usage._guarded("codex-cli", lambda _id: {"used": int(float("inf"))})["status"] == "unavailable"
