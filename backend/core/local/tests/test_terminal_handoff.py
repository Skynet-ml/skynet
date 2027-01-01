"""Tests for the hand-off terminal: prompt marks, ``run_line``, the line checks and the agent routes.

Each test that starts a shell sets ``HOME`` to a temp folder, so no dotfile of the user loads.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from core.api.auth import get_authenticated_user
from core.api.routers import local_terminal
from core.api.routers.local_runtime import require_local_mode
from core.config import settings
from core.local import app_terminal, cli_accounts
from core.local.shell_integration import MarkReader, launch
from core.service_gateway.agents.generalist import _needs_approval, chat_rule_allowed
from core.storage.models import Base

_SHELLS = [s for s in ("/bin/bash", "/bin/zsh") if shutil.which(s)]


# The shell reports a command as started before it forks it, and a Ctrl+C in between reaches only the shell
# (SKY-1430). This line prints ``ready-7`` from the command itself, so a test can press Ctrl+C when there is a
# command to stop.
_READY_SLEEP = "sh -c 'printf ready-%s 7; exec sleep 30'"


async def _command_runs(terminal: app_terminal.AppTerminal) -> None:
    """Wait until the command of ``_READY_SLEEP`` itself runs in the shell.

    Args:
        terminal: The shell.
    """
    assert await app_terminal._until(lambda: "ready-7" in terminal.output, 15.0)


def _mark(nonce: str, body: str) -> str:
    """Build one prompt mark as the shell hooks print it.

    Args:
        nonce: The shell's nonce.
        body: ``P;<exit>`` or ``C``.

    Returns:
        The OSC sequence.
    """
    return f"\x1b]6973;{nonce};{body}\x07"


def test_mark_reader_joins_a_split_mark_and_skips_a_foreign_nonce() -> None:
    """A mark split across two reads counts once; a mark with another nonce counts never."""
    own, other = "a" * 32, "b" * 32
    reader = MarkReader(own)
    whole = _mark(own, "P;3") + "$ " + _mark(other, "C") + _mark(own, "C")
    cut = len(whole) - 3
    assert reader.scan(whole[:cut]) == [("P", 3)]
    assert reader.scan(whole[cut:]) == [("C", None)]
    assert reader.rest == ""


@pytest.mark.skipif(not shutil.which("/bin/bash"), reason="needs bash")
def test_bash_keeps_the_users_debug_trap(tmp_path: Path) -> None:
    """A DEBUG trap from the user's files still runs, with ``$_`` as it was, and the marks still print."""
    (tmp_path / ".bash_profile").write_text('trap \'echo "user $_" >> "$HOME/log"\' DEBUG\n')
    argv, env, nonce = launch("/bin/bash", {"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
    out = subprocess.run(
        argv, check=False, input="true lastarg\necho hi\nexit\n", env=env, capture_output=True, text=True, timeout=30
    )
    assert "user lastarg" in (tmp_path / "log").read_text().splitlines()
    assert _mark(nonce or "", "C") + "hi" in out.stdout


@pytest.mark.parametrize("shell", _SHELLS)
def test_the_prompt_shows_the_environment_and_folder_in_bold(shell: str, tmp_path: Path) -> None:
    """The prompt has the bold marks; a command sees the user's own prompt text.

    Args:
        shell: The shell's path.
        tmp_path: The home folder.
    """
    zsh = shell.endswith("zsh")
    plain = "(base) %1~ %# " if zsh else r"(base) \W \$ "
    (tmp_path / (".zshrc" if zsh else ".bash_profile")).write_text(f"PS1='{plain}'\n")
    argv, env, _ = launch(shell, {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "TERM": "xterm"})
    script = """printf 'one=<%s>\\n' "$PS1"\nprintf 'two=<%s>\\n' "$PS1"\nexit\n"""
    argv = [*argv, "-i"] if zsh else argv
    done = subprocess.run(
        argv, check=False, env=env, input=script, capture_output=True, text=True, timeout=30, cwd=tmp_path
    )
    shown = done.stdout + done.stderr
    assert f"one=<{plain}>" in shown
    assert f"two=<{plain}>" in shown
    assert "\x1b[1m(base) \x1b[22m\x1b[1m" in shown


@pytest.mark.parametrize(
    ("shell", "line"),
    [
        (shell, line)
        for shell, line in [
            ("/bin/bash", r"PS1='\[\e]0;\w\a\]\W \$ '"),
            ("/bin/zsh", r"PS1=$'%{\e]0;%~\a%}%1~ %# '"),
            ("/bin/zsh", r"""setopt prompt_subst; PS1='%{$(print -n "\e]0;%~\a")%}%1~ %# '"""),
            ("/bin/zsh", r"""setopt prompt_subst; PS1='%{$(print -n "\033]0;%~\a")%}%1~ %# '"""),
        ]
        if shell in _SHELLS
    ],
)
def test_a_window_title_in_the_prompt_stays_as_it_is(shell: str, line: str, tmp_path: Path) -> None:
    """A folder inside a title sequence gets no bold marks, because they would end the title early.

    Args:
        shell: The shell's path.
        line: The prompt line of the user's startup file.
        tmp_path: The home folder.
    """
    zsh = shell.endswith("zsh")
    (tmp_path / (".zshrc" if zsh else ".bash_profile")).write_text(f"{line}\n")
    argv, env, _ = launch(shell, {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "TERM": "xterm"})
    argv = [*argv, "-i"] if zsh else argv
    done = subprocess.run(
        argv, check=False, env=env, input="exit\n", capture_output=True, text=True, timeout=30, cwd=tmp_path
    )
    shown = done.stdout + done.stderr
    assert "\x1b]0;~\x07" in shown
    assert "\x1b[1m~" not in shown


@pytest.mark.skipif(not shutil.which("/bin/zsh"), reason="needs zsh")
def test_zsh_history_stays_in_the_users_folder(tmp_path: Path) -> None:
    """``/etc/zshrc`` reads HISTFILE from the hook folder; the tab points it back at the user's folder."""
    argv, env, _ = launch("/bin/zsh", {"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
    out = subprocess.run(
        [*argv, "-i"],
        check=False,
        input="print -r -- HF=$HISTFILE\nexit\n",
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    histfile = out.stdout.rsplit("HF=", 1)[1].split("\n", 1)[0]
    assert histfile in ("", str(tmp_path / ".zsh_history"))


@pytest.mark.parametrize(
    ("line", "refused"),
    [
        ("aws sso login --profile skynet", False),
        ("", True),
        ("echo a\necho b", True),
        ("echo é", True),
        ("sleep 9 &", True),
        ("true && echo ok", False),
        ("x" * 4001, True),
    ],
)
def test_check_line(line: str, refused: bool) -> None:
    """Only one printable ASCII line that runs in the foreground passes."""
    assert (app_terminal.check_line(line) is not None) is refused


async def test_parse_error_reports_a_broken_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shell's ``-n`` check refuses an unclosed quote and passes a good line."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    assert await app_terminal.parse_error("echo 'open") is not None
    assert await app_terminal.parse_error("echo ok | wc -c") is None


async def test_parse_error_skips_a_shell_whose_n_flag_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell outside the known set (nushell's ``-n`` runs the line) is never started."""
    monkeypatch.setattr(app_terminal, "default_shell", lambda: "/opt/homebrew/bin/nu")
    started: list[object] = []
    monkeypatch.setattr(app_terminal.subprocess, "run", lambda *a, **k: started.append(a))
    assert await app_terminal.parse_error("echo 'open") is None
    assert started == []


@pytest.fixture(params=_SHELLS)
def chat(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """Give a chat whose shell is bash or zsh under a temp ``HOME``, and close it after the test.

    Args:
        request: The fixture request; its param is the shell.
        monkeypatch: The patcher.
        tmp_path: The temp ``HOME``.

    Yields:
        The chat id.
    """
    monkeypatch.setenv("SHELL", request.param)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    yield "chat-handoff"
    app_terminal.close("chat-handoff")


async def test_run_line_follows_the_command_to_its_exit_code(chat: str) -> None:
    """A typed line starts, the shell reports running, then idle with the exit code."""
    terminal = app_terminal.ensure(chat, "agent")
    assert await app_terminal.run_line(terminal, "sleep 1; (exit 7)") == "typed"
    assert terminal.phase() == "running"
    await app_terminal.wait_for_end(terminal, 10.0)
    assert (terminal.phase(), terminal.last_exit) == ("idle", 7)


async def test_run_line_waits_out_a_busy_shell_and_stop_ends_it(chat: str) -> None:
    """A second line while a command runs is ``busy``; Ctrl+C stops the command with 130."""
    terminal = app_terminal.ensure(chat, "agent")
    assert await app_terminal.run_line(terminal, _READY_SLEEP) == "typed"
    assert await app_terminal.run_line(terminal, "echo late") == "busy"
    await _command_runs(terminal)
    assert await app_terminal.stop(terminal) == "idle"
    assert terminal.last_exit == 130


async def test_stop_works_when_the_server_ignores_ctrl_c(chat: str) -> None:
    """A server started in the background ignores SIGINT; its shells must not inherit that."""
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        terminal = app_terminal.ensure(chat, "agent")
    finally:
        signal.signal(signal.SIGINT, before)
    assert await app_terminal.run_line(terminal, _READY_SLEEP) == "typed"
    await _command_runs(terminal)
    assert await app_terminal.stop(terminal) == "idle"
    assert terminal.last_exit == 130


async def test_run_line_never_types_over_the_users_half_line(chat: str) -> None:
    """A line the user started at the prompt makes the run ``in_use``."""
    terminal = app_terminal.ensure(chat, "user")
    assert await app_terminal.run_line(terminal, "true") == "typed"
    await app_terminal.wait_for_end(terminal, 5.0)
    terminal.user_input("ech")
    assert await app_terminal.run_line(terminal, "echo agent") == "in_use"


@pytest.mark.parametrize("key", ["\x1b[A", "\x1b[3~", "\x1b[H"])
async def test_run_line_counts_an_edit_key_as_typing(chat: str, key: str) -> None:
    """An arrow, Delete or Home key edits the prompt line, so the run is ``in_use``."""
    terminal = app_terminal.ensure(chat, "user")
    assert await app_terminal.run_line(terminal, "true") == "typed"
    await app_terminal.wait_for_end(terminal, 5.0)
    terminal.user_input(key)
    assert await app_terminal.run_line(terminal, "echo agent") == "in_use"


@pytest.mark.parametrize(
    "reply", ["\x1b[12;40R", "\x1b[I", "\x1b[O", "\x1b[?1;2c", "\x1b]11;rgb:0/0/0\x1b\\", "\x1b[0n", "\x1b[?3;5R"]
)
def test_terminal_replies_do_not_count_as_typing(reply: str) -> None:
    """A cursor, focus, device or color reply from the tab is not the user's key."""
    terminal = app_terminal.AppTerminal()
    terminal.write = lambda data: None  # type: ignore[method-assign]
    terminal.user_input(reply)
    assert not terminal.user_typed


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    """Serve the terminal routes with a fake user who owns every chat, and ``/bin/bash`` as the shell.

    Args:
        monkeypatch: The patcher.
        tmp_path: The temp ``HOME``.

    Yields:
        The test client.
    """
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(local_terminal, "owns_chat", lambda *_: True)
    # A new shell reads the chat's folder from the database; no chat of these tests has one.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(local_terminal.create_local_terminal_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: SimpleNamespace(username="u")
    app.dependency_overrides[require_local_mode] = lambda: None
    with TestClient(app) as test_client:
        yield test_client
    app_terminal.close("chat-route")


def test_agent_run_opens_no_tab_and_reports_the_end(client: TestClient) -> None:
    """``terminal_run`` asks for no tab and returns the finished command's exit code."""
    body = {"conversation_id": "chat-route", "command": "echo handed-off; (exit 2)", "wait_seconds": 10}
    reply = client.post("/agent/terminal/run", json=body).json()
    assert reply["status"] == "queued"
    assert "tab" not in reply
    assert reply["terminal"]["outcome"] == "typed"
    assert reply["terminal"]["phase"] == "idle"
    assert reply["terminal"]["last_exit"] == 2
    assert "handed-off" in reply["terminal"]["screen"]


def test_the_terminal_opens_on_the_pick_or_gives_the_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unusable account is a 409 with its reason, and a run on it starts no shell."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    gone = {"accounts": {"codex-cli": "0" * 32}}
    reply = client.post("/local/terminal/chat-route", json=gone)
    assert (reply.status_code, reply.json()) == (409, {"detail": "removed"})
    ran = client.post("/local/terminal/chat-route/run", json={"command": "true", **gone})
    assert ran.json()["outcome"] == "shell_not_started"
    assert app_terminal.get("chat-route") is None
    work = cli_accounts.add("codex-cli").id
    line = {"command": 'test "$(basename "$CODEX_HOME")" = "$W"'.replace("$W", work), "accounts": {"codex-cli": work}}
    client.post("/local/terminal/chat-route/run", json=line)
    terminal = app_terminal.get("chat-route")
    assert terminal is not None
    deadline = time.monotonic() + 10
    while terminal.last_exit is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert terminal.last_exit == 0


def test_the_close_question_names_the_program_in_the_users_shell(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An idle shell gives no program, and a running command gives its name."""
    # The test guard refuses ps.
    monkeypatch.setattr(app_terminal, "_ps", lambda column, _: {"tpgid": "4", "comm": "/bin/sleep"}[column])
    monkeypatch.setattr(app_terminal.AppTerminal, "foreground_busy", lambda _: False)
    path = "/local/terminal/chat-route/activity"
    assert client.get(path).json() == {"running": False, "command": None}
    client.post("/local/terminal/chat-route/run", json={"command": "true"})
    deadline = time.monotonic() + 10
    while client.get(path).json()["running"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert client.get(path).json() == {"running": False, "command": None}
    client.post("/local/terminal/chat-route/run", json={"command": "sleep 30"})
    assert client.get(path).json() == {"running": True, "command": "sleep"}


def test_agent_run_refuses_a_broken_line(client: TestClient) -> None:
    """A line that does not parse is refused before any key is typed."""
    reply = client.post("/agent/terminal/run", json={"conversation_id": "chat-route", "command": "echo 'x"}).json()
    assert (reply["status"], reply["code"]) == ("error", "syntax")
    assert app_terminal.get("chat-route") is None


def test_agent_stop_leaves_the_users_shell_alone(client: TestClient) -> None:
    """The Run button opens the shell as the user's, so the agent's stop is ``not_yours``."""
    ran = client.post("/local/terminal/chat-route/run", json={"command": "sleep 30"}).json()
    assert ran["outcome"] == "typed"
    reply = client.post("/agent/terminal/stop", json={"conversation_id": "chat-route"}).json()
    assert (reply["status"], reply["code"]) == ("error", "not_yours")
    terminal = app_terminal.get("chat-route")
    assert terminal is not None
    assert terminal.phase() == "running"


def test_agent_stop_ends_its_own_command(client: TestClient) -> None:
    """A command the agent started stops with Ctrl+C."""
    client.post(
        "/agent/terminal/run", json={"conversation_id": "chat-route", "command": _READY_SLEEP, "wait_seconds": 0}
    )
    terminal = app_terminal.get("chat-route")
    assert terminal is not None
    asyncio.run(_command_runs(terminal))
    reply = client.post("/agent/terminal/stop", json={"conversation_id": "chat-route"}).json()
    assert reply["terminal"]["phase"] == "idle"
    assert reply["terminal"]["last_exit"] == 130


def test_agent_close_keeps_the_ended_shell_for_the_tab(client: TestClient) -> None:
    """After ``close`` the tab still reads the shell as exited, so it shows Restart, not a dead view."""
    client.post("/agent/terminal/run", json={"conversation_id": "chat-route", "command": "sleep 30", "wait_seconds": 0})
    reply = client.post("/agent/terminal/stop", json={"conversation_id": "chat-route", "close": True}).json()
    assert reply["terminal"]["phase"] == "exited"
    output = client.get("/local/terminal/chat-route/output")
    assert output.status_code == 200
    assert output.json()["status"] != "running"


def test_the_agent_keeps_control_after_the_tab_starts_its_closed_shell_again(client: TestClient) -> None:
    """The open tab starts a new shell at once, and the user typed nothing, so the agent may still stop it."""
    client.post("/agent/terminal/run", json={"conversation_id": "chat-route", "command": "sleep 30", "wait_seconds": 0})
    client.post("/agent/terminal/stop", json={"conversation_id": "chat-route", "close": True})
    assert client.post("/local/terminal/chat-route").json()["status"] == "running"
    client.post("/agent/terminal/run", json={"conversation_id": "chat-route", "command": "sleep 30", "wait_seconds": 0})
    reply = client.post("/agent/terminal/stop", json={"conversation_id": "chat-route"}).json()
    assert reply["status"] == "queued"
    assert reply["terminal"]["phase"] == "idle"


def test_a_shell_that_the_user_typed_in_starts_again_as_the_users(client: TestClient) -> None:
    """After the user typed in the agent's shell, its replacement is the user's."""
    first = app_terminal.ensure("chat-route", "agent")
    first.user_typed = True
    app_terminal.end("chat-route")
    assert app_terminal.ensure("chat-route").opened_by == "user"


def test_an_ended_shell_is_replaced_before_its_status_changes(client: TestClient) -> None:
    """The thread that reads the shell records its end late, and a new shell starts anyway."""
    first = app_terminal.ensure("chat-route")
    # The thread needs this lock to record the end.
    with first.write_lock:
        app_terminal.end("chat-route")
        assert first.status == "running"
        assert app_terminal.ensure("chat-route") is not first


def test_each_tab_has_its_own_shell(client: TestClient) -> None:
    """Tab 1 gets a second shell; closing it leaves tab 0, the agent's shell, running."""
    first = client.post("/local/terminal/chat-route").json()
    second = client.post("/local/terminal/chat-route?tab=1").json()
    assert first["id"] != second["id"]
    assert client.get("/local/terminal/chat-route/output?tab=1").json()["id"] == second["id"]
    assert client.delete("/local/terminal/chat-route?tab=1").json() == {"closed": True}
    assert app_terminal.get(app_terminal.key("chat-route", 1)) is None
    found = app_terminal.get("chat-route")
    assert found is not None
    assert found.status == "running"
    assert client.post("/local/terminal/chat-route?tab=100").status_code == 422


def test_closing_the_first_tab_leaves_the_other_tabs_running(client: TestClient) -> None:
    """The route's close stops only the tab it names, tab 0 too."""
    client.post("/local/terminal/chat-route")
    client.post("/local/terminal/chat-route?tab=1")
    assert client.delete("/local/terminal/chat-route").json() == {"closed": True}
    assert app_terminal.get("chat-route") is None
    second = app_terminal.get(app_terminal.key("chat-route", 1))
    assert second is not None
    assert second.status == "running"


def test_a_draft_shell_belongs_to_the_user_who_opened_it(client: TestClient) -> None:
    """Another local user cannot read, type into, close or take a draft's shell."""
    draft = "draft-7c1d"
    app = cast(FastAPI, client.app)
    try:
        assert client.post(f"/local/terminal/{draft}?tab=1").status_code == 200
        assert client.post(f"/local/terminal/{draft}").status_code == 200
        app.dependency_overrides[get_authenticated_user] = lambda: SimpleNamespace(username="other")
        assert client.post(f"/local/terminal/{draft}").status_code == 404
        assert client.post(f"/local/terminal/{draft}/run", json={"command": "true"}).status_code == 404
        assert client.get(f"/local/terminal/{draft}%231/output").status_code == 404
        assert client.get(f"/local/terminal/{draft}/output").status_code == 404
        assert client.post(f"/local/terminal/{draft}/input", json={"data": "x"}).status_code == 404
        assert client.delete(f"/local/terminal/{draft}").status_code == 404
        assert client.post(f"/local/terminal/{draft}/adopt?chat=chat-route").status_code == 404
        assert app_terminal.get(draft) is not None
    finally:
        app_terminal.close(draft)


def test_calls_on_a_draft_with_no_shell_keep_no_owner(client: TestClient) -> None:
    """Only a started shell records an owner, so made-up draft keys cannot grow the table."""
    path = "/local/terminal/draft-none"
    assert client.get(f"{path}/output").status_code == 404
    assert client.post(f"{path}/input", json={"data": "x"}).status_code == 404
    assert client.post(f"{path}/run", json={"command": "echo 'open"}).json()["outcome"] == "syntax"
    assert client.delete(path).json() == {"closed": True}
    assert client.post(f"{path}/adopt?chat=chat-route").json() == {"moved": {}}
    assert app_terminal._DRAFTS == {}


@pytest.mark.parametrize("key", ["\u0003", "\u0004", "\u001a", "\u001c", "\u0019"])
def test_agent_write_refuses_signal_keys_in_the_users_shell(client: TestClient, key: str) -> None:
    """``terminal_write`` cannot stop a command in a shell the user opened, as ``terminal_stop`` cannot."""
    client.post("/local/terminal/chat-route/run", json={"command": "sleep 30"})
    body = {"conversation_id": "chat-route", "data": f"x{key}", "wait_seconds": 0}
    reply = client.post("/agent/terminal/write", json=body).json()
    assert (reply["status"], reply["code"]) == ("error", "not_yours")
    terminal = app_terminal.get("chat-route")
    assert terminal is not None
    assert terminal.phase() == "running"


def test_agent_write_never_types_over_the_users_half_line(client: TestClient) -> None:
    """A line the user started at the prompt makes the agent's write ``in_use``."""
    client.post("/agent/terminal/run", json={"conversation_id": "chat-route", "command": "true", "wait_seconds": 5})
    terminal = app_terminal.get("chat-route")
    assert terminal is not None
    terminal.user_input("ech")
    body = {"conversation_id": "chat-route", "data": "rm -rf ~\r", "wait_seconds": 0}
    reply = client.post("/agent/terminal/write", json=body).json()
    assert (reply["status"], reply["code"]) == ("error", "in_use")


def test_half_line_guard_holds_in_a_shell_with_no_prompt_marks(client: TestClient) -> None:
    """With no prompt marks, the user's half line blocks the agent until Enter, Ctrl+C or Ctrl+U ends it."""
    client.post("/agent/terminal/run", json={"conversation_id": "chat-route", "command": "true", "wait_seconds": 5})
    terminal = app_terminal.get("chat-route")
    assert terminal is not None
    terminal.marks = None
    body = {"conversation_id": "chat-route", "data": "echo agent\r", "wait_seconds": 0}
    terminal.user_input("ech")
    assert client.post("/agent/terminal/write", json=body).json()["code"] == "in_use"
    terminal.user_input("\u0015")
    assert client.post("/agent/terminal/write", json=body).json()["status"] == "queued"


@pytest.mark.parametrize("tool", ["terminal_run", "terminal_write"])
def test_terminal_typing_asks_as_a_command_does(tool: str) -> None:
    """Typing into the user's shell asks in Supervised and Auto-accept edits, and no chat rule covers it."""
    assert _needs_approval(tool, "supervised")
    assert _needs_approval(tool, "auto_accept_edits")
    assert not chat_rule_allowed(tool)


def test_ensure_starts_one_shell_for_racing_callers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Two callers that open the same chat's shell at once get the same shell, and no shell is left behind."""
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("HOME", str(tmp_path))
    gate = threading.Barrier(4)
    found: list[app_terminal.AppTerminal] = []

    def open_shell() -> None:
        """Wait for the other callers, then open the chat's shell."""
        gate.wait()
        found.append(app_terminal.ensure("chat-race", "user"))

    callers = [threading.Thread(target=open_shell) for _ in range(4)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()
    try:
        assert len({id(terminal) for terminal in found}) == 1
    finally:
        app_terminal.close("chat-race")


def test_new_chat_draft_shell_opens_and_moves_to_the_saved_chat(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new chat's tab opens a draft shell with no saved chat, and keeps it after the first message."""
    monkeypatch.setattr(local_terminal, "owns_chat", lambda _engine, _user, chat: chat == "chat-route")
    draft = "draft-0f8e2a1c"
    try:
        assert client.post("/local/terminal/chat-other").status_code == 404
        opened = client.post(f"/local/terminal/{draft}").json()
        assert client.post(f"/local/terminal/{draft}/adopt?chat=chat-other").status_code == 404
        assert client.post("/local/terminal/chat-route/adopt?chat=chat-route").status_code == 404
        assert client.post(f"/local/terminal/{draft}/adopt?chat=chat-route").json() == {"moved": {}}
        assert client.get("/local/terminal/chat-route/output").json()["id"] == opened["id"]
        assert app_terminal.get(draft) is None
    finally:
        app_terminal.close(draft)


def test_adopt_reports_the_tab_that_the_agents_shell_moved(client: TestClient) -> None:
    """The agent opens the chat's shell before the adopt call; both shells run on, also after a retry."""
    draft = "draft-race"
    mine = client.post(f"/local/terminal/{draft}").json()["id"]
    body = {"conversation_id": "chat-route", "command": "true"}
    assert client.post("/agent/terminal/run", json=body).json()["terminal"]["outcome"]
    for _ in range(2):
        assert client.post(f"/local/terminal/{draft}/adopt?chat=chat-route").json() == {"moved": {"0": 1}}
    assert client.post("/local/terminal/chat-route?tab=1").json()["id"] == mine
    assert client.post("/local/terminal/chat-route").json()["id"] != mine


def test_a_late_request_with_an_adopted_draft_key_starts_no_shell(client: TestClient) -> None:
    """An open or a Run that arrives after the adopt call is refused, also when the draft had no shell yet."""
    draft = "draft-late"
    client.post(f"/local/terminal/{draft}/adopt?chat=chat-route")
    assert client.post(f"/local/terminal/{draft}?tab=1").status_code == 503
    late = client.post(f"/local/terminal/{draft}/run", json={"command": "true"}).json()
    assert late["outcome"] == "shell_not_started"
    assert app_terminal.get(draft) is None
    assert app_terminal.get(app_terminal.key(draft, 1)) is None


def test_agent_write_reports_an_unreadable_account_list(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``terminal_write`` answers with its error code when the shell has no usable account."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    cli_accounts.add("codex-cli")
    (tmp_path / "state/cli-accounts/accounts.json").write_text("{damaged")
    body = {"conversation_id": "chat-route", "data": "x", "wait_seconds": 0}
    reply = client.post("/agent/terminal/write", json=body)
    assert reply.json() == {"status": "error", "code": "shell_not_started"}
