"""Tests for the host CLI sign-in terminal, with a fake login script in place of a real CLI."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import textwrap
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import AsyncMock

import pytest

from core import platform_compat
from core.config import settings
from core.local import (
    claude_code,
    cli_accounts,
    cli_probe,
    cli_session,
    cli_settings,
    host_login,
    provider_usage,
    run_clis,
    terminal,
)
from core.local.chat_providers import kept_clis, registry
from core.local.chat_providers.acp import AcpChatProvider, AcpError
from core.local.chat_providers.base import BackgroundEnded, Notice
from core.platform_compat import IS_WINDOWS

_FAKE_LOGIN = textwrap.dedent(
    """
    import sys
    print("\\x1b[1mSign in\\x1b[0m")
    print("Open https://example.test/device?flow=" + "x" * 150)
    print("Code: ABCD-EFGH")
    print("Type yes:", end=" ", flush=True)
    answer = sys.stdin.readline().strip()
    print("got " + answer, flush=True)
    sys.exit(0 if answer == "yes" else 3)
    """
)


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Point the ``muse`` sign-in at a fake script.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The provider id.
    """
    script = tmp_path / "fake_login.py"
    script.write_text(_FAKE_LOGIN)
    monkeypatch.setitem(host_login.COMMANDS, "muse", (sys.executable, [str(script)]))
    monkeypatch.setattr(host_login, "find_cli", lambda name: name)
    monkeypatch.setitem(registry.PROVIDERS, "muse", object())
    monkeypatch.setenv("SHELL", "/bin/sh")
    yield "muse"
    host_login.cancel("muse")


async def _wait(provider_id: str, check: Any, seconds: float = 10.0) -> dict[str, Any]:
    """Poll the sign-in until ``check`` holds.

    Args:
        provider_id: The provider.
        check: A test on the state.
        seconds: How long to wait.

    Returns:
        The state.
    """
    for _ in range(int(seconds / 0.05)):
        found = host_login.state(provider_id)
        if found and check(found):
            return found
        await asyncio.sleep(0.05)
    raise AssertionError(host_login.state(provider_id))


def _shown(provider_id: str, text: str) -> bool:
    """Tell whether the terminal shows a text.

    Args:
        provider_id: The provider.
        text: The text.

    Returns:
        Whether the cleaned output has it.
    """
    return text in host_login._SESSIONS[provider_id].raw


async def test_shell_runs_typed_command_then_ends_with_its_code(fake_cli: str) -> None:
    """The login shell runs the typed command; output streams raw; its exit ends the shell."""
    await host_login.start(fake_cli)
    found = await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    assert found["status"] == "running"
    assert found["url"] == "https://example.test/device?flow=" + "x" * 150
    assert found["user_code"] == "ABCD-EFGH"
    streamed = await host_login.output(fake_cli, 0, 0.0)
    assert streamed is not None
    assert "\x1b[1mSign in\x1b[0m" in streamed["data"]
    assert "fake_login.py" in streamed["data"]
    later = await host_login.output(fake_cli, streamed["offset"], 0.0)
    assert later is not None
    assert (later["data"], later["offset"]) == ("", streamed["offset"])

    host_login.write(fake_cli, "yes\r")
    found = await _wait(fake_cli, lambda s: s["status"] != "running")
    assert (found["status"], found["exit_code"]) == ("done", 0)
    assert _shown(fake_cli, "got yes")


_URL_TEXT = "https://example.test/device"


@pytest.mark.parametrize(
    ("provider_id", "text", "opens_page"),
    [
        ("claude-code", f"Opening browser to sign in\u2026\nIf the browser didn't open, visit: {_URL_TEXT}", True),
        ("codex-cli", f"If your browser did not open, navigate to this URL to authenticate:\n{_URL_TEXT}", True),
        ("copilot", f"Opening your browser...\nIf it doesn't open automatically, visit:\n{_URL_TEXT}", True),
        ("copilot", f"Failed to open browser. Open the link above to sign in.\n{_URL_TEXT}", False),
        ("antigravity", f"Open this URL in a browser to sign in with Google:\n{_URL_TEXT}", True),
        ("antigravity", f"{_URL_TEXT}\nFailed to open browser: exit status 1", False),
        ("acp:cursor", f"If your browser didn't open, use this link:\n{_URL_TEXT}", True),
        ("acp:cursor", f"Open a browser and navigate to this link: {_URL_TEXT}", False),
        ("opencode", f"Authorization started\n{_URL_TEXT}\nWaiting for authorization...", True),
        ("pi", f"{_URL_TEXT}\n(Enter to open browser and copy code)", True),
        ("fx", f"Open this URL to sign in with Codex:\n{_URL_TEXT}", True),
        ("kiro", "Confirm the following code in the browser\nCode: ABCD-EFGH", True),
        ("kiro", f"Code: ABCD-EFGH\nOpen this URL: {_URL_TEXT}", False),
        ("muse", f"Press Enter to open it in your browser:\n{_URL_TEXT}", True),
        ("muse", f"{_URL_TEXT}\nCouldn't open a browser", False),
        (
            "acp:kimi-code",
            f"If the browser did not open, paste the URL above and enter code: ABCD-EFGH\n{_URL_TEXT}",
            True,
        ),
        ("acp:goose", f"Failed to open browser automatically\nPlease visit {_URL_TEXT}", False),
        ("acp:autohand", f"Could not open browser automatically. Please visit the URL above.\n{_URL_TEXT}", False),
    ],
)
def test_state_says_who_opens_the_page(
    provider_id: str, text: str, opens_page: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app opens the page only when the CLI says that it did not, so no sign-in gives two tabs."""
    monkeypatch.setattr(host_login._Session, "write", lambda self, keys: None)
    session = host_login._Session(provider_id, "login")
    session.feed(text.encode())
    assert session.state()["opens_page"] is opens_page


@pytest.mark.parametrize(
    ("prompt", "sent"),
    [
        ("Press Enter to open it in your browser:", ["\r"]),
        ("(Enter to open browser and copy code)", ["\r"]),
        ("press enter to open this in your browser, or use the URL manually.", ["\r"]),
        ("Opening browser for Kimi device login:", []),
        ("Open this URL to sign in with Codex:", []),
    ],
)
async def test_a_page_behind_enter_opens_by_itself_once(
    prompt: str, sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI that waits for Enter gets one Enter, also when it draws its question again."""
    monkeypatch.setattr(host_login, "_ENTER_SECONDS", 0.0)
    keys: list[str] = []
    monkeypatch.setattr(host_login._Session, "write", lambda self, data: keys.append(data))
    session = host_login._Session("muse", "login")
    # The question can arrive in two parts.
    for part in (prompt[:12], prompt[12:], "\n" + prompt):
        session.feed(part.encode())
    await asyncio.sleep(0.1)
    assert keys == sent


async def test_resize_reaches_the_command(fake_cli: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A resize sets the terminal size that the command reads."""
    script = tmp_path / "size.py"
    script.write_text(
        "import os, sys\n"
        "print('size', os.get_terminal_size(), flush=True)\n"
        "sys.stdin.readline()\n"
        "print('size', os.get_terminal_size(), flush=True)\n"
    )
    monkeypatch.setitem(host_login.COMMANDS, "muse", (sys.executable, [str(script)]))
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "columns=100, lines=30"))
    host_login.resize(fake_cli, 120, 40)
    host_login.write(fake_cli, "\r")
    await _wait(fake_cli, lambda s: _shown(fake_cli, "columns=120, lines=40"))


async def test_failed_exit_is_failed(fake_cli: str) -> None:
    """A non-zero exit is a failed sign-in."""
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    host_login.write(fake_cli, "no\r")
    found = await _wait(fake_cli, lambda s: s["status"] != "running")
    assert (found["status"], found["exit_code"]) == ("failed", 3)


async def test_cancel_stops_the_command(fake_cli: str) -> None:
    """Cancel kills the command and forgets the sign-in."""
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    proc = host_login._SESSIONS[fake_cli].proc
    host_login.cancel(fake_cli)
    assert host_login.state(fake_cli) is None
    assert proc is not None
    assert proc.poll() is not None


@pytest.fixture
async def kept_ends() -> AsyncIterator[dict[str, list[BackgroundEnded | Notice]]]:
    """Keep one CLI with open work for ``muse`` and one for another provider.

    Yields:
        The ends that each provider's chat hears.
    """
    # The count is global, and a test in another file can leave one.
    kept_clis.sign_outs.clear()
    ends: dict[str, list[BackgroundEnded | Notice]] = {"muse": [], "codex-cli": []}
    for provider_id, heard in ends.items():
        kept_clis.kept[provider_id] = kept_clis.KeptCli(
            provider_id=provider_id,
            proc=await asyncio.create_subprocess_exec("sleep", "60", start_new_session=True),
            loop=asyncio.get_running_loop(),
            open_tasks={"task"},
            task_calls={"task": "call"},
            on_background_end=heard.extend,
        )
    procs = [entry.proc for entry in kept_clis.kept.values()]
    yield ends
    kept_clis.kill_all()
    kept_clis.sign_outs.clear()
    await asyncio.gather(*(proc.wait() for proc in procs))


async def test_a_login_drops_the_cached_limits(fake_cli: str) -> None:
    """The Usage tab reads new limits right after a login, not the ones from before it."""
    assert provider_usage._cached("other", lambda: {"status": "none"}) == {"status": "none"}
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    host_login.write(fake_cli, "yes\r")
    await _wait(fake_cli, lambda s: s["status"] == "done")
    assert provider_usage._cached("other", lambda: {"status": "ok"}) == {"status": "ok"}
    provider_usage.clear_cache()


async def test_a_new_login_stops_the_kept_clis_of_its_provider(
    fake_cli: str, kept_ends: dict[str, list[BackgroundEnded | Notice]]
) -> None:
    """After a login that succeeds, no kept CLI holds the old login, and the chat hears why its work is lost."""
    proc = kept_clis.kept[fake_cli].proc
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    assert set(kept_clis.kept) == {fake_cli, "codex-cli"}
    host_login.write(fake_cli, "yes\r")
    await _wait(fake_cli, lambda s: s["status"] == "done")
    # The wizard closes as soon as it sees the success.
    task = host_login._SESSIONS[fake_cli].task
    await asyncio.to_thread(host_login.cancel, fake_cli)
    assert task is not None
    await asyncio.wait([task])
    await asyncio.wait_for(proc.wait(), 5)
    assert set(kept_clis.kept) == {"codex-cli"}
    lost = [BackgroundEnded("call", "lost", kept_clis.LOST_SIGNED_OUT)]
    assert kept_ends == {fake_cli: lost, "codex-cli": []}


@pytest.mark.parametrize("how", ["done", "failed", "cancelled"])
@pytest.mark.parametrize("who", ["bare", "first", "added"])
@pytest.mark.parametrize("vendor", ["pi", "opencode", "fx"])
async def test_only_a_completed_login_clears_the_limit_of_its_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vendor: str, who: str, how: str
) -> None:
    """The new sign-in can be another subscription; the other account keeps its limit.

    Args:
        tmp_path: Holds the state folder and the fake CLI.
        monkeypatch: The patcher.
        vendor: The provider.
        who: The account that signs in; ``bare`` is the provider id alone.
        how: How the login ends.
    """
    script = tmp_path / "fake_login.py"
    script.write_text(_FAKE_LOGIN)
    fake = tmp_path / "fake-cli"
    fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}"\n')
    fake.chmod(0o755)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(host_login, "find_cli", lambda _name: str(fake))
    monkeypatch.setitem(registry.PROVIDERS, vendor, object())
    monkeypatch.setenv("SHELL", "/bin/sh")
    # A completed login counts here, and the count is global.
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())
    remembered: list[str] = []
    monkeypatch.setattr(run_clis, "remember_sign_in", remembered.append)
    work = cli_accounts.add(vendor).id
    for account in (cli_accounts.FIRST, work):
        cli_accounts.mark_limited(vendor, account, None)
        cli_accounts.mark_limited(vendor, account, None, "seven_day_opus")
    key = {"bare": vendor, "first": f"{vendor}@first", "added": f"{vendor}@{work}"}[who]
    try:
        await host_login.start(key)
        await _wait(key, lambda s: _shown(key, "Type yes"))
        task = host_login._SESSIONS[key].task
        if how == "cancelled":
            await asyncio.to_thread(host_login.cancel, key)
        else:
            host_login.write(key, "yes\r" if how == "done" else "no\r")
        assert task is not None
        await asyncio.wait([task], timeout=10)
    finally:
        host_login.cancel(key)
    signed_in = (work if who == "added" else cli_accounts.FIRST) if how == "done" else None
    for row in cli_accounts.accounts(vendor):
        assert (row.limited, row.limited_for("seven_day_opus")) == (row.id != signed_in, row.id != signed_in)
    # The provider reads as signed in only after a login of its own first account.
    assert remembered == ([vendor] if how == "done" and who != "added" else [])


@pytest.mark.parametrize("how", ["failed", "cancelled", "install"])
async def test_no_other_end_stops_a_kept_cli(
    fake_cli: str, kept_ends: dict[str, list[BackgroundEnded | Notice]], how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed or cancelled login leaves the old login in place, and an install changes no login."""
    if how == "install":
        monkeypatch.setitem(host_login.provider_choices.INSTALL_COMMANDS, fake_cli, "true")
        monkeypatch.setitem(registry.PROVIDERS, fake_cli, _FakeCli())
        await host_login.start(fake_cli, "install")
    else:
        await host_login.start(fake_cli)
        await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    session = host_login._SESSIONS[fake_cli]
    if how == "failed":
        host_login.write(fake_cli, "no\r")
    elif how == "cancelled":
        await asyncio.to_thread(host_login.cancel, fake_cli)
    assert session.task is not None
    await asyncio.wait([session.task], timeout=10)
    assert session.task.done()
    assert session.status == ("done" if how == "install" else "failed")
    assert set(kept_clis.kept) == {fake_cli, "codex-cli"}
    assert kept_ends == {fake_cli: [], "codex-cli": []}
    assert not kept_clis.sign_outs


@pytest.mark.parametrize(
    ("signed_in", "status"), [(True, "done"), (False, "failed"), (None, "failed")], ids=["yes", "no", "unknown"]
)
async def test_a_kiro_that_is_already_signed_in_ends_as_signed_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signed_in: bool | None, status: str
) -> None:
    """Kiro refuses a login while it is signed in; its own answer decides, and no old answer is used.

    Args:
        tmp_path: Holds the fake CLI.
        monkeypatch: The patcher.
        signed_in: What Kiro says when it is asked after the refusal.
        status: How the sign-in ends.
    """
    script = tmp_path / "refuse.py"
    script.write_text("import sys\nprint('error: Already logged in')\nsys.exit(1)\n")
    monkeypatch.setitem(host_login.COMMANDS, "kiro", (sys.executable, [str(script)]))
    monkeypatch.setattr(host_login, "find_cli", lambda name: name)
    monkeypatch.setitem(registry.PROVIDERS, "kiro", object())
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(run_clis, "_listed_sign_ins", {})
    monkeypatch.setattr(run_clis, "_sign_ins_ended", {})
    monkeypatch.setattr(cli_session, "_ask_kiro", lambda: signed_in)
    # The answer from before the user signed in elsewhere.
    monkeypatch.setattr(cli_session, "_kiro_answers", [(time.monotonic(), False)])
    try:
        await host_login.start("kiro")
        await _wait("kiro", lambda s: s["status"] != "running")
        found = host_login.state("kiro")
        task = host_login._SESSIONS["kiro"].task
        assert task is not None
        await asyncio.wait([task], timeout=10)
        assert host_login.state("kiro") == found
    finally:
        host_login.cancel("kiro")
    # The first end that the app sees is the right one.
    assert found is not None
    assert (found["status"], found["error"]) == (status, None)
    assert cli_session.chat_sign_in("kiro") is signed_in


@pytest.mark.parametrize("vendor", ["claude-code", "codex-cli"])
@pytest.mark.parametrize(("answer", "status"), [(True, "done"), (None, "done"), (False, "failed")])
async def test_a_login_ends_well_only_when_the_cli_does_not_say_signed_out(
    monkeypatch: pytest.MonkeyPatch, vendor: str, answer: bool | None, status: str
) -> None:
    """T3 Code asks Claude and Codex after the login, so a login that saved nothing is not a success.

    Args:
        monkeypatch: The patcher.
        vendor: The provider.
        answer: What the CLI says after its login ended with exit code 0.
        status: How the sign-in ends.
    """
    monkeypatch.setattr(host_login, "own_sign_in", lambda _provider_id, _account_id: answer)
    session = host_login._Session(vendor)
    session.status = "done"
    await host_login._ask_the_cli(session)
    assert (session.status, session.error) == (status, None if status == "done" else "sign_in_failed")


@pytest.mark.parametrize("how", ["failed", "cancelled"])
async def test_every_ended_login_forgets_the_old_answers(
    fake_cli: str, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The sign-in can finish in the browser while its terminal ends badly.

    Args:
        fake_cli: The provider.
        monkeypatch: The patcher.
        how: How the login ends.
    """
    monkeypatch.setattr(cli_session, "_kiro_answers", [])
    monkeypatch.setattr(cli_session, "_codex_answers", {})
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    cli_session._codex_answers["first", None] = (time.monotonic(), False)
    task = host_login._SESSIONS[fake_cli].task
    if how == "failed":
        host_login.write(fake_cli, "no\r")
        await _wait(fake_cli, lambda s: s["status"] == "failed")
    else:
        await asyncio.to_thread(host_login.cancel, fake_cli)
        assert task is not None
        await asyncio.wait([task], timeout=10)
    assert cli_session._codex_answers == {}


async def test_overlapping_starts_leave_one_shell(fake_cli: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two starts at once for one provider leave only the tracked sign-in's shell running."""
    made: list[Any] = []

    class Recorded(host_login._Session):
        """A sign-in that the test can find after ``start`` replaces it."""

        def __init__(self, *args: Any) -> None:
            """Record the new sign-in.

            Args:
                *args: The sign-in's arguments.
            """
            super().__init__(*args)
            made.append(self)

    monkeypatch.setattr(host_login, "_Session", Recorded)
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    await asyncio.gather(host_login.start(fake_cli), host_login.start(fake_cli))
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"))
    tracked = host_login._SESSIONS[fake_cli]
    others = [session for session in made if session is not tracked]
    assert len(others) == 2
    for _ in range(100):
        if all(session.proc is None or session.proc.poll() is not None for session in others):
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("a replaced sign-in shell still runs")


async def test_a_visible_sign_in_has_its_task(fake_cli: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``cancel`` that finds a sign-in can always cancel its task too."""

    class Checked(dict):
        """The sign-ins, refusing one that has no task yet."""

        def __setitem__(self, key: str, value: Any) -> None:
            """Store a sign-in only when its task is attached.

            Args:
                key: The provider.
                value: The sign-in.
            """
            assert value.task is not None, "a cancel in this gap would leave the task running"
            super().__setitem__(key, value)

    monkeypatch.setattr(host_login, "_SESSIONS", Checked())
    await host_login.start(fake_cli)
    host_login.cancel(fake_cli)


async def test_missing_binary_and_unknown_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing CLI fails with ``not_installed``; a provider with no sign-in is refused."""
    monkeypatch.setattr(host_login, "find_cli", lambda name: None)
    monkeypatch.setitem(registry.PROVIDERS, "fx", object())
    found = await host_login.start("fx")
    found = await _wait("fx", lambda s: s["status"] != "running")
    assert (found["status"], found["error"]) == ("failed", "not_installed")
    host_login.cancel("fx")

    async def no_refresh() -> None:
        """Skip the registry refresh."""

    monkeypatch.setattr(registry, "_refresh", no_refresh)
    with pytest.raises(host_login.LoginError, match="unknown_provider"):
        await host_login.start("nope")


@pytest.mark.parametrize("provider_id", sorted({*cli_accounts.VENDORS, *host_login.COMMANDS, *host_login._OWN_LOGIN}))
async def test_every_built_in_cli_signs_in_in_the_terminal(monkeypatch: pytest.MonkeyPatch, provider_id: str) -> None:
    """The terminal is the only sign-in, so each one starts there and its state names no other way."""
    ran = _record_commands(monkeypatch)
    monkeypatch.setattr(host_login, "find_cli", lambda name: f"/x/{name}")
    monkeypatch.setattr(host_login, "shell_env", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(host_login, "LOGIN_SECONDS", 0)
    monkeypatch.setattr(host_login, "_PI_PROMPT_SECONDS", 0)
    monkeypatch.setattr(host_login._Session, "write", lambda _session, _data: None)
    session = host_login._Session(provider_id)
    await host_login._run(session, registry.PROVIDERS.get(provider_id))
    assert len(ran) == 1
    assert not {"mode", "phase", "interaction", "method_id"} & set(session.state())


def test_terminal_method_forms() -> None:
    """The spec ``terminal`` method and Zed's legacy meta form both resolve; others do not."""
    spec = [
        {"id": "agent", "name": "Agent"},
        {"id": "t", "name": "Terminal", "type": "terminal", "args": ["--login"], "env": {"A": 1}},
    ]
    assert host_login._terminal_method(spec) == {
        "name": "Terminal",
        "command": None,
        "args": ["--login"],
        "env": {"A": "1"},
    }
    legacy = [
        {"id": "x", "name": "X", "_meta": {"terminal-auth": {"command": "tool", "args": ["auth"], "label": "Log in"}}}
    ]
    assert host_login._terminal_method(legacy) == {"name": "Log in", "command": "tool", "args": ["auth"], "env": {}}
    assert host_login._terminal_method([{"id": "k", "type": "env_var"}]) is None


class _FakeAgentSession:
    """Stands in for a registry agent's ACP session: it records what the probe sends."""

    seen: dict[str, Any] = {}
    methods: list[dict[str, Any]] = []
    script = ""
    auth_method: str | None = "should-be-cleared"
    refuse = False

    def client_capabilities(self) -> dict[str, Any]:
        """Return the agent's base capabilities.

        Returns:
            The capabilities.
        """
        return {"fs": {"readTextFile": True}, "_meta": {"other": 1}}

    async def _start(self, cwd: Path, env: dict[str, str]) -> None:
        """Record the capabilities and answer ``initialize``.

        Args:
            cwd: The folder.
            env: Extra environment.
        """
        self.seen.update(capabilities=self.client_capabilities(), auth_method=self.auth_method, env=self.launch_env())
        self._folder = cwd
        self._init = {"authMethods": self.methods}
        self._binary = sys.executable

    def launch_args(self) -> list[str]:
        """Return the agent's launch args (here the fake login script).

        Returns:
            The args.
        """
        return [self.script]

    def launch_env(self) -> dict[str, str]:
        """Return the agent's launch environment.

        Returns:
            The environment.
        """
        return {"PATH": "/usr/bin:/bin"}

    async def _request(self, method: str, params: dict[str, Any], wait: float | None = None) -> Any:
        """Record an ACP request.

        Args:
            method: The method.
            params: The params.
            wait: The time limit.

        Returns:
            An empty result.
        """
        self.seen.setdefault("requests", []).append(method)
        if method == "session/new" and self.refuse:
            raise AcpError("refused", method, -32603)
        return {}

    async def close(self) -> None:
        """Record the close, and whether the start folder is still there."""
        self.seen["closed"] = self._folder.is_dir()


class _FakeFactory:
    """A registry agent factory with the fake session class."""

    provider_id = "acp:fake"
    label = "Fake"
    _session_class = _FakeAgentSession


async def test_acp_terminal_method_runs_agent_command_with_method_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe asks for terminal auth, then the shell runs the agent's command plus the method's args."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    script = tmp_path / "fake_login.py"
    script.write_text(_FAKE_LOGIN)
    _FakeAgentSession.seen = {}
    _FakeAgentSession.script = str(script)
    _FakeAgentSession.methods = [{"id": "login", "name": "Log in", "type": "terminal", "args": [], "env": {"X": "1"}}]
    session = host_login._Session("acp:fake")
    try:
        await host_login._start_acp(session, cast(Any, _FakeFactory()))
        caps = _FakeAgentSession.seen["capabilities"]
        assert caps["auth"] == {"terminal": True}
        assert caps["_meta"] == {"other": 1, "terminal-auth": True}
        assert _FakeAgentSession.seen["auth_method"] is None
        assert _FakeAgentSession.seen["closed"] is True
        assert session.method == "Log in"
        for _ in range(200):
            if session.raw.count("ABCD-EFGH"):
                break
            await asyncio.sleep(0.05)
        assert session.state()["user_code"] == "ABCD-EFGH"
    finally:
        session.kill()


def test_failed_agent_command_shows_its_last_lines() -> None:
    """The error text has the last five visible lines, as in T3; a built-in CLI keeps its terminal instead."""
    session = host_login._Session("acp:fake")
    session.feed(b"one\r\ntwo\r\n\r\nthree\r\nfour\r\n10%\r90%\r\n\x1b[31mNo network\x1b[0m\r\n")
    session.status, session.exit_code = "failed", 3
    session.settled.set()
    found = session.state()
    assert (found["error"], found["detail"]) == ("command_failed", "two three four 90% No network")
    session.feed(b"x" * 900)
    assert session.state()["detail"] == "…" + "x" * 499
    session.provider_id = "muse"
    assert (session.state()["error"], session.state()["detail"]) == (None, None)


@pytest.mark.parametrize("method", [{"id": "oauth", "name": "Sign in with browser"}, {"id": "key", "type": "env_var"}])
async def test_acp_with_no_terminal_sign_in_opens_its_cli(
    monkeypatch: pytest.MonkeyPatch, method: dict[str, Any]
) -> None:
    """The terminal is the only sign-in, so a browser or key method is not used."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    ran = _record_commands(monkeypatch)
    monkeypatch.setattr(_FakeAgentSession, "script", "--acp")
    _FakeAgentSession.seen = {}
    _FakeAgentSession.methods = [method]
    session = host_login._Session("acp:fake")
    await host_login._start_acp(session, cast(Any, _FakeFactory()))
    assert ran == [[sys.executable]]
    assert not _FakeAgentSession.seen.get("requests")
    assert _FakeAgentSession.seen["closed"] is True


def _record_commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record the terminal's commands in place of running them; an empty one is a plain shell.

    Args:
        monkeypatch: The patcher.

    Returns:
        The commands.
    """
    ran: list[list[str]] = []

    async def run(_session: Any, _env: dict[str, str], argv: list[str]) -> None:
        """Record a command."""
        ran.append(argv)

    monkeypatch.setattr(host_login, "_run_command", run)
    monkeypatch.setattr(host_login, "_spawn", lambda _session, _env, _argv=None: ran.append([]))
    return ran


@pytest.mark.parametrize(
    ("provider_id", "binary", "args", "expected"),
    [
        ("acp:fake", "/x/agent", ["--acp"], ["/x/agent"]),
        ("acp:cursor", "/x/cursor-agent", ["acp"], ["/x/cursor-agent", "login"]),
        ("acp:fake", "/x/amp-acp", [], []),
        ("acp:fake", "/x/code-acp", ["acp"], []),
    ],
)
async def test_terminal_method_opens_the_agents_own_cli(
    monkeypatch: pytest.MonkeyPatch, provider_id: str, binary: str, args: list[str], expected: list[str]
) -> None:
    """The CLI starts without its ACP arguments; a program that speaks ACP only gives a shell."""

    class Agent(_FakeAgentSession):
        """An agent that cannot start before a sign-in."""

        _binary: str | None = None

        async def _start(self, cwd: Path, env: dict[str, str]) -> None:
            """Fail once the program is known."""
            self._folder, self._binary = cwd, binary
            raise AcpError("sign in first", "initialize")

        def launch_args(self) -> list[str]:
            """Return the ACP arguments."""
            return args

    ran = _record_commands(monkeypatch)
    factory = SimpleNamespace(provider_id=provider_id, label="Fake", _session_class=Agent)
    session = host_login._Session(provider_id)
    await host_login._start_agent_terminal(session, cast(Any, factory))
    assert ran == [expected]


async def test_terminal_sign_in_replaces_the_saved_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check runs without the old key, and a good sign-in removes it."""
    seen: list[dict[str, str]] = []
    cleared: list[str] = []

    class Agent(_FakeAgentSession):
        """An agent that starts with a saved key."""

        def launch_env(self) -> dict[str, str]:
            """Return the environment with the saved key."""
            return {"PATH": "/usr/bin:/bin", "CURSOR_API_KEY": "old"}

        async def _start(self, cwd: Path, env: dict[str, str]) -> None:
            """Record the environment."""
            await super()._start(cwd, env)
            seen.append(self.launch_env())

    monkeypatch.setattr(host_login.cli_settings, "keys_env", lambda _id: {"CURSOR_API_KEY": "old"})
    monkeypatch.setattr(host_login.cli_settings, "user_env", lambda _id: {})
    monkeypatch.setattr(host_login.cli_settings, "clear_keys", cleared.append)
    factory = cast(Any, SimpleNamespace(provider_id="acp:cursor", _session_class=Agent))
    session = host_login._Session("acp:cursor")
    session.status, session.exit_code = "done", 0
    await host_login._check_terminal(session, factory)
    assert seen == [{"PATH": "/usr/bin:/bin"}]
    assert cleared == ["acp:cursor"]


async def test_leaving_the_agents_cli_after_a_sign_in_is_done(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+C ends the CLI with an error, so the agent's answer decides."""
    for refuse, expected in ((False, "done"), (True, "failed")):
        monkeypatch.setattr(_FakeAgentSession, "refuse", refuse)
        session = host_login._Session("acp:fake")
        session.status, session.exit_code = "failed", 130
        await host_login._check_terminal(session, cast(Any, _FakeFactory()))
        assert session.status == expected


async def test_copilot_terminal_runs_its_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Copilot's own login command runs in the terminal."""
    ran = _record_commands(monkeypatch)
    monkeypatch.setattr(host_login, "find_cli", lambda _name: "/x/copilot")
    monkeypatch.setattr(host_login, "shell_env", lambda **_kwargs: {})
    await host_login._start_cli_terminal(host_login._Session("copilot"))
    assert ran == [["/x/copilot", "login"]]


class _FakeStore:
    """A secret store in memory, so no test writes the real Keychain."""

    saved: dict[str, str] = {}

    def __init__(self, _folder: str) -> None:
        """Take the state folder, as the real store does."""

    def save(self, account: str, value: str) -> None:
        """Save a secret.

        Args:
            account: Its name.
            value: Its value.
        """
        self.saved[account] = value

    def load(self, account: str) -> str | None:
        """Read a secret.

        Args:
            account: Its name.

        Returns:
            Its value.
        """
        return self.saved.get(account)

    def delete(self, account: str) -> None:
        """Remove a secret.

        Args:
            account: Its name.
        """
        self.saved.pop(account, None)


def _keep_keys(agent: str, value: str, expires_at: int | None = None) -> None:
    """Store a sign-in key as an earlier version of the app left it.

    Args:
        agent: The agent's provider id.
        value: The key's value.
        expires_at: When the key stops working, in milliseconds since 1970.
    """
    name = cli_settings._KEY_PREFIX + "CURSOR_API_KEY"
    _FakeStore("").save(cli_settings._account(agent, name), value)
    entry: dict[str, Any] = {"program": None, "env": {}, "values": {}, "secrets": [name]}
    if expires_at is not None:
        entry[cli_settings._KEYS_EXPIRE] = expires_at
    cli_settings._save({agent: entry})


def test_an_expired_key_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After its date a saved key counts as no key; a new key with no date replaces it."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(cli_settings, "SecretStore", _FakeStore)
    monkeypatch.setattr(_FakeStore, "saved", {})
    agent, now = "acp:cursor", int(time.time() * 1000)
    _keep_keys(agent, "old-key", now + 60_000)
    assert cli_settings.keys_env(agent) == {"CURSOR_API_KEY": "old-key"}
    monkeypatch.setattr(cli_settings.time, "time", lambda: now / 1000 + 61)
    assert not cli_settings.has_keys(agent)
    assert cli_settings.keys_env(agent) == {}
    _keep_keys(agent, "new-key")
    assert cli_settings.keys_env(agent) == {"CURSOR_API_KEY": "new-key"}


class _FakeCli:
    """A built-in CLI provider with only a binary name."""

    binary = "fakecli"


async def test_install_runs_vendor_command_then_checks_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The install types the vendor command; it is done only when the binary is then found."""
    script = tmp_path / "fake_install.py"
    script.write_text("print('installing fakecli', flush=True)\n")
    command = f"{sys.executable} {script}"
    monkeypatch.setitem(host_login.provider_choices.INSTALL_COMMANDS, "muse", command)
    monkeypatch.setitem(registry.PROVIDERS, "muse", _FakeCli())
    monkeypatch.setenv("SHELL", "/bin/sh")
    found_binary: list[str | None] = ["/usr/local/bin/fakecli"]
    monkeypatch.setattr(host_login, "find_cli", lambda name: found_binary[0] if name == "fakecli" else None)
    try:
        started = await host_login.start("muse", "install")
        assert started["kind"] == "install"
        found = await _wait("muse", lambda s: s["status"] != "running")
        assert (found["status"], found["exit_code"], found["error"]) == ("done", 0, None)
        assert _shown("muse", "installing fakecli")

        found_binary[0] = None
        await host_login.start("muse", "install")
        # The shell's own end shows ``done`` first; the binary check that follows sets the final status (SKY-1429).
        task = host_login._SESSIONS["muse"].task
        assert task is not None
        await asyncio.wait_for(task, 10.0)
        found = await _wait("muse", lambda s: s["status"] != "running")
        assert (found["status"], found["error"]) == ("failed", "install_failed")
    finally:
        host_login.cancel("muse")


async def test_install_of_provider_without_command_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A built-in provider with no install command has no install here."""
    monkeypatch.setitem(registry.PROVIDERS, "nocmd", _FakeCli())
    with pytest.raises(host_login.LoginError, match="unknown_provider"):
        await host_login.start("nocmd", "install")


class _FakeCatalog:
    """A registry catalog whose install succeeds or fails on demand."""

    def __init__(self, error: Exception | None) -> None:
        """Set up the catalog.

        Args:
            error: The error the install raises, or ``None`` for a good install.
        """
        self.error = error
        self.resolved: list[str] = []

    async def resolve(self, agent_id: str) -> tuple[str, list[str], dict[str, str], str | None]:
        """Record the install, then fail or return a launch.

        Args:
            agent_id: The registry id.

        Returns:
            A fake launch.

        Raises:
            Exception: The configured error.
        """
        self.resolved.append(agent_id)
        if self.error:
            raise self.error
        return "/bin/true", [], {}, None


async def test_install_agent_uses_catalog_and_reports_in_terminal() -> None:
    """A registry agent installs through the catalog; its result shows as terminal lines."""
    provider = host_login.RegistryProviderFactory.__new__(host_login.RegistryProviderFactory)
    catalog = _FakeCatalog(None)
    provider._catalog, provider._agent_id, provider.label = cast(Any, catalog), "kimi-code", "Kimi Code"
    session = host_login._Session("acp:kimi-code", "install")
    await host_login._install_agent(session, provider)
    assert catalog.resolved == ["kimi-code"]
    assert session.status == "done"
    assert "Kimi Code is installed." in session.raw

    provider._catalog = cast(Any, _FakeCatalog(host_login.RegistryError("download_failed", "no archive")))
    failed = host_login._Session("acp:kimi-code", "install")
    with pytest.raises(host_login.LoginError, match="install_failed"):
        await host_login._install_agent(failed, provider)
    assert "no archive" in failed.raw


@pytest.mark.parametrize("kind", ["login", "install"])
async def test_an_empty_account_id_is_refused(monkeypatch: pytest.MonkeyPatch, kind: Any) -> None:
    """A registry agent's id with a bare ``@`` starts no session."""
    provider = host_login.RegistryProviderFactory.__new__(host_login.RegistryProviderFactory)
    provider._catalog = cast(Any, _FakeCatalog(host_login.RegistryError("x", "fake")))
    provider._agent_id, provider.label = "x", "X"
    monkeypatch.setitem(host_login.registry.PROVIDERS, "acp:x", provider)
    try:
        with pytest.raises(host_login.LoginError, match="unknown_provider"):
            await host_login.start("acp:x@", kind)
    finally:
        host_login._SESSIONS.pop("acp:x@", None)


@pytest.fixture
def fake_windows(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str] | None, dict[str, str]]]:
    """Make the sign-in run its Windows branch, and record each start in place of a terminal.

    Args:
        monkeypatch: The patcher.

    Returns:
        The command and the environment of each start.
    """
    starts: list[tuple[list[str] | None, dict[str, str]]] = []

    def start(
        session: host_login._Session, env: dict[str, str], cwd: Path | None = None, argv: list[str] | None = None
    ) -> None:
        """Record a start, and end the sign-in well.

        Args:
            session: The sign-in.
            env: The environment.
            cwd: The start folder.
            argv: The command.
        """
        starts.append((argv, env))
        session.status = "done"

    monkeypatch.setattr(host_login, "IS_WINDOWS", True)
    monkeypatch.setattr(host_login._Session, "start", start)
    return starts


async def test_windows_says_why_a_batch_file_does_not_start(
    fake_windows: list[tuple[list[str] | None, dict[str, str]]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unknown batch file never starts, and the terminal names it."""
    monkeypatch.setattr(claude_code, "IS_WINDOWS", True)
    shim = tmp_path / "x.cmd"
    shim.write_text("@echo off\nstart calc\n")
    session = host_login._Session("muse")
    with pytest.raises(host_login.LoginError, match="start_failed"):
        await host_login._run_command(session, {}, [str(shim), "login"])
    assert fake_windows == []
    assert "x.cmd does not name a program" in session.raw


def test_windows_finds_an_agent_on_absolute_path_folders_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first ``PATH`` folder wins, and a program in the current folder never starts."""
    there = {r"C:\bin\tool.cmd", r"C:\later\tool.exe", r".\tool.exe", "tool.exe", r"C:\bin\tool"}
    monkeypatch.setattr(terminal.os.path, "isfile", lambda path: path in there)
    assert host_login._windows_binary("tool", r".;;C:\bin;C:\later") == r"C:\bin\tool.cmd"
    assert host_login._windows_binary("tool.exe", r"C:\bin;C:\later") == r"C:\later\tool.exe"
    assert host_login._windows_binary(r"D:\own\tool.exe", "") == r"D:\own\tool.exe"
    for name, path in (("tool", "."), ("tool", ""), (r".\tool.exe", r"C:\later"), ("other", r"C:\bin")):
        with pytest.raises(host_login.LoginError, match="start_failed"):
            host_login._windows_binary(name, path)


# An ACP agent that names the sign-ins of its first argument, and that signs in with ``--login``.
_FAKE_AGENT = textwrap.dedent(
    """
    import json, sys
    if "--login" in sys.argv:
        print("signed in", flush=True)
        sys.exit(0)
    for line in sys.stdin:
        message = json.loads(line)
        result = {"protocolVersion": 1, "authMethods": json.loads(sys.argv[1])}
        if message.get("method") != "initialize":
            result = {}
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
    """
)


@pytest.mark.parametrize(
    "real_system",
    [
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("unix", marks=pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")),
    ],
)
@pytest.mark.parametrize("kind", ["terminal", "agent", "none"])
async def test_windows_signs_in_an_acp_agent(
    real_system: str, kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """A real agent process lists its sign-ins, signs in and stops, with no ``os.killpg``.

    Args:
        real_system: The system of this case.
        kind: The sign-in that the agent names.
        tmp_path: Holds the agent.
        monkeypatch: The patcher.
        request: Gives the fake Windows on Unix.
    """
    if real_system == "unix":
        request.getfixturevalue("fake_windows")
        monkeypatch.setattr(kept_clis, "IS_WINDOWS", True)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(cli_probe, "IS_WINDOWS", True)
        monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
        # Unix refuses the flags of Windows.
        monkeypatch.setattr(platform_compat, "_CREATE_NEW_PROCESS_GROUP", 0)
        monkeypatch.setattr(platform_compat, "_CREATE_NO_WINDOW", 0)
        monkeypatch.delattr(os, "killpg")
    script = tmp_path / "agent.py"
    script.write_text(_FAKE_AGENT)
    login = {"id": "x", "name": "X"}
    methods = {
        "terminal": [{**login, "type": "terminal", "args": ["--login"]}],
        "agent": [login],
        "none": [{**login, "type": "env_var"}],
    }[kind]
    started: list[Any] = []

    class _Agent(AcpChatProvider):
        """The fake agent, as a chat session."""

        provider_id = "acp:fake"

        def __init__(self) -> None:
            """Use this Python as the agent's program."""
            super().__init__(sys.executable)

        def launch_args(self) -> list[str]:
            """Return the script and its sign-ins.

            Returns:
                The arguments.
            """
            return [str(script), json.dumps(methods)]

        async def close(self) -> None:
            """Keep the process for the test, then close."""
            started.append(self._proc)
            await super().close()

    provider: Any = SimpleNamespace(
        provider_id="acp:fake",
        label="Fake",
        _session_class=_Agent,
        installed=lambda: True,
        agent=lambda: {"version": kind},
    )
    # Without this variable many Windows programs do not start.
    assert _Agent().launch_env()["SYSTEMROOT"] == os.environ["SYSTEMROOT"]
    session = host_login._Session("acp:fake")
    try:
        if kind != "terminal":
            shells: list[Any] = []
            monkeypatch.setattr(host_login, "_spawn", lambda *args: shells.append(args))
            await host_login._start_acp(session, provider)
            assert len(shells) == 1
        else:
            await host_login._start_acp(session, provider)
            for _ in range(600):
                if session.status != "running":
                    break
                await asyncio.sleep(0.05)
            assert session.status == "done"
            assert session.method == "X"
        if real_system == "windows" and kind == "terminal":
            assert "signed in" in session.raw
        # A second close of the same agent finds no process.
        ended = [proc for proc in started if proc is not None]
        assert len(ended) == (1 if kind == "terminal" else 2)
        assert all(proc.returncode is not None for proc in ended)
    finally:
        await asyncio.to_thread(session.kill)


@pytest.mark.parametrize("folder", [{}, {"FX_HOME": r"C:\a=b"}])
async def test_windows_signs_in_an_account_with_no_shell(
    fake_windows: list[tuple[list[str] | None, dict[str, str]]],
    folder: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command runs directly, on the account's folder or none, without another account's token or folder."""
    monkeypatch.setattr(cli_accounts, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_accounts, "_login_folder", lambda vendor, account: folder)
    monkeypatch.setattr(host_login, "find_cli", lambda name: r"C:\x\fx.exe")
    env = {"PATH": "P", "CLAUDE_CODE_OAUTH_TOKEN": "fake", "FX_HOME": "other"}
    monkeypatch.setattr(host_login, "shell_env", lambda **_: env)
    key = "fx@a1"
    assert await host_login._find_provider(key) is registry.PROVIDERS["fx"]
    await host_login._start_account(host_login._Session(key))
    argv = [r"C:\x\fx.exe", "login"]
    assert fake_windows == [(argv, {"PATH": "P", **folder})]


async def test_windows_refuses_a_removed_account(
    fake_windows: list[tuple[list[str] | None, dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account that is gone starts nothing, and the user sees why."""
    monkeypatch.setattr(host_login, "find_cli", lambda name: r"C:\x\fx.exe")
    with pytest.raises(host_login.LoginError, match="removed"):
        await host_login._start_account(host_login._Session("fx@gone"))
    assert fake_windows == []


async def test_windows_install_of_a_built_in_cli_is_refused(
    fake_windows: list[tuple[list[str] | None, dict[str, str]]],
) -> None:
    """The install commands need a Unix shell, so Windows starts none of them."""
    session = host_login._Session("muse", "install")
    with pytest.raises(host_login.LoginError, match="install_failed"):
        await host_login._install_cli(session, _FakeCli())
    assert fake_windows == []
    assert "fakecli" in session.raw


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
async def test_real_windows_sign_in_runs_the_command_itself(fake_cli: str) -> None:
    """On real Windows the fake CLI runs in the terminal, gets the answer, and its code ends the sign-in."""
    await host_login.start(fake_cli)
    found = await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"), 60)
    assert (found["status"], found["user_code"]) == ("running", "ABCD-EFGH")
    # The link is longer than a line of the terminal.
    assert found["url"] == "https://example.test/device?flow=" + "x" * 150
    host_login.write(fake_cli, "yes\r")
    found = await _wait(fake_cli, lambda s: s["status"] != "running", 30)
    assert (found["status"], found["exit_code"]) == ("done", 0)


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
async def test_real_windows_sign_in_shows_text_with_no_viewer(fake_cli: str) -> None:
    """The console host does not wait for an answer from a viewer that is not there."""
    await host_login.start(fake_cli)
    await _wait(fake_cli, lambda s: _shown(fake_cli, "Sign in"), 10)


async def test_a_google_sign_in_is_settled_after_its_old_type_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page reads the settings when the sign-in is settled, so the old type must be gone by then.

    Args:
        tmp_path: Holds the state folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())
    monkeypatch.setattr(run_clis, "remember_sign_in", lambda _vendor: None)
    settled: list[bool] = []

    async def finish(session: host_login._Session, *_args: Any) -> None:
        """End the sign-in well.

        Args:
            session: The sign-in.
            *_args: Unused.
        """
        session.status = "done"
        session.finished.set()

    def save_settings(_vendor: str, _change: dict[str, Any]) -> None:
        """Record whether somebody could read the settings before this change.

        Args:
            _vendor: The provider.
            _change: The change.
        """
        settled.append(host_login._SESSIONS["antigravity"].settled.is_set())

    for name in ("_run_command", "_start_cli_terminal", "_start_account", "_start_acp"):
        monkeypatch.setattr(host_login, name, finish)
    monkeypatch.setattr(host_login, "_ask_the_cli", AsyncMock())
    monkeypatch.setattr(host_login, "find_cli", lambda name: f"/fake/{name}")
    monkeypatch.setattr(cli_settings, "save_settings", save_settings)
    try:
        await host_login.start("antigravity")
        session = host_login._SESSIONS["antigravity"]
        assert session.task is not None
        await asyncio.wait([session.task], timeout=10)
        assert (settled, session.settled.is_set()) == ([False], True)
    finally:
        host_login.cancel("antigravity")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["login", "install"])
async def test_with_an_engine_in_wsl_nothing_signs_in_or_installs_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: Literal["login", "install"]
) -> None:
    """The terminal of Windows would change the CLI of Windows, which the engine does not use."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(host_login, "_run", AsyncMock())
    added = cli_accounts.add("codex-cli").id
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    for provider in ("opencode",) if kind == "install" else ("codex-cli", "opencode", f"codex-cli@{added}"):
        with pytest.raises(host_login.LoginError, match="not_available"):
            await host_login.start(provider, kind)
