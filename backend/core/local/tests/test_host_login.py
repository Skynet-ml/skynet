"""Tests for the host CLI sign-in terminal, with a fake login script in place of a real CLI."""

from __future__ import annotations

import asyncio
import ntpath
import sys
import textwrap
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from core.local import cli_accounts, host_login, provider_usage
from core.local.chat_providers import kept_clis, registry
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
    assert host_login._agent_method(spec) == spec[0]
    assert host_login._agent_method([{"id": "k", "type": "env_var"}]) is None


class _FakeAgentSession:
    """Stands in for a registry agent's ACP session: it records what the probe sends."""

    seen: dict[str, Any] = {}
    methods: list[dict[str, Any]] = []
    script = ""
    auth_method: str | None = "should-be-cleared"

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
        self.seen.update(capabilities=self.client_capabilities(), auth_method=self.auth_method)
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
        self.seen["request"] = (method, params)
        return {}

    async def close(self) -> None:
        """Record the close."""
        self.seen["closed"] = True


class _FakeFactory:
    """A registry agent factory with the fake session class."""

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


async def test_acp_agent_method_authenticates_without_terminal() -> None:
    """With only an ``agent`` method, the probe calls ``authenticate`` and the sign-in is done."""
    _FakeAgentSession.seen = {}
    _FakeAgentSession.methods = [{"id": "oauth", "name": "Sign in with browser"}]
    session = host_login._Session("acp:fake")
    await host_login._start_acp(session, cast(Any, _FakeFactory()))
    assert _FakeAgentSession.seen["request"] == ("authenticate", {"methodId": "oauth"})
    assert (session.mode, session.status, session.method) == ("agent", "done", "Sign in with browser")
    assert session.output == ""


async def test_acp_with_no_sign_in_is_refused() -> None:
    """An agent with only an env-var method has no sign-in here."""
    _FakeAgentSession.methods = [{"id": "key", "type": "env_var"}]
    with pytest.raises(host_login.LoginError, match="no_sign_in"):
        await host_login._start_acp(host_login._Session("acp:fake"), cast(Any, _FakeFactory()))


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
    provider._catalog, provider._agent_id, provider.label = cast(Any, catalog), "gemini", "Gemini"
    session = host_login._Session("acp:gemini", "install")
    await host_login._install_agent(session, provider)
    assert catalog.resolved == ["gemini"]
    assert session.status == "done"
    assert "Gemini is installed." in session.raw

    provider._catalog = cast(Any, _FakeCatalog(host_login.RegistryError("download_failed", "no archive")))
    failed = host_login._Session("acp:gemini", "install")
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


# The lines of real ``.cmd`` files that matter: npm for a script, npm for a native program, and pnpm.
_NPM_SCRIPT = (
    'IF EXIST "%dp0%\\node.exe" (\n  SET "_prog=%dp0%\\node.exe"\n) ELSE (\n  SET "_prog=node"\n)\n'
    'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%" --no-warnings '
    ' "%dp0%\\node_modules\\x\\bin\\x" %*\n'
)
_NPM_PROGRAM = '@ECHO off\nCALL :find_dp0\n"%dp0%\\node_modules\\x\\bin\\x.exe"   %*\n'
_PNPM_SCRIPT = (
    '@IF EXIST "%~dp0\\node.exe" (\n  "%~dp0\\node.exe"  "%~dp0\\..\\store\\x.js" %*\n) ELSE (\n'
    '  node  "%~dp0\\..\\store\\x.js" %*\n)\n'
)
_NODE = r"C:\Node\node.exe"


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
    monkeypatch.setattr(
        host_login, "find_program", lambda name, path: _NODE if (name, path) == ("node.exe", "P") else None
    )
    return starts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_NPM_SCRIPT, [_NODE, "--no-warnings", r"node_modules\x\bin\x"]),
        (_NPM_PROGRAM, [r"node_modules\x\bin\x.exe"]),
        (_PNPM_SCRIPT, [_NODE, r"..\store\x.js"]),
    ],
)
@pytest.mark.usefixtures("fake_windows")
def test_windows_starts_the_program_of_a_cmd_file(tmp_path: Path, text: str, expected: list[str]) -> None:
    """A ``.cmd`` file of npm or pnpm gives its real program, so no ``cmd.exe`` reads the arguments."""
    shim = tmp_path / "x.CMD"
    shim.write_text(text)
    *first, target = expected
    program = ntpath.normpath(ntpath.join(str(tmp_path), target))
    assert host_login._real_program(str(shim), "P") == [*first, program]


@pytest.mark.usefixtures("fake_windows")
def test_windows_runs_npx_and_a_plain_program_and_refuses_another_batch_file(tmp_path: Path) -> None:
    """Node's own ``npx.cmd`` has another form, and an unknown batch file never starts."""
    npx = r"C:\Node\node_modules\npm\bin\npx-cli.js"
    assert host_login._real_program(r"C:\Node\npx.cmd", "P") == [_NODE, npx]
    assert host_login._real_program(r"C:\x\claude.exe", "P") == [r"C:\x\claude.exe"]
    other = tmp_path / "x.cmd"
    other.write_text("@echo off\nstart calc\n")
    with pytest.raises(host_login.LoginError, match="start_failed"):
        host_login._real_program(str(other), "P")
    shim = tmp_path / "y.cmd"
    shim.write_text(_NPM_SCRIPT)
    with pytest.raises(host_login.LoginError, match="start_failed"):
        host_login._real_program(str(shim), "no node here")


@pytest.mark.parametrize("folder", [{}, {"CLAUDE_CONFIG_DIR": r"C:\a=b"}])
async def test_windows_signs_in_an_account_with_no_shell(
    fake_windows: list[tuple[list[str] | None, dict[str, str]]],
    folder: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command runs directly, on the account's folder or none, without another account's token or folder."""
    monkeypatch.setattr(cli_accounts, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_accounts, "_login_folder", lambda vendor, account: folder)
    monkeypatch.setattr(host_login, "find_cli", lambda name: r"C:\x\claude.exe")
    env = {"PATH": "P", "CLAUDE_CODE_OAUTH_TOKEN": "fake", "CLAUDE_CONFIG_DIR": "other"}
    monkeypatch.setattr(host_login, "shell_env", lambda **_: env)
    key = "claude-code@a1"
    assert await host_login._find_provider(key) is registry.PROVIDERS["claude-code"]
    await host_login._start_account(host_login._Session(key, method_id="sso"))
    argv = [r"C:\x\claude.exe", "auth", "login", "--sso"]
    assert fake_windows == [(argv, {"PATH": "P", **folder})]


async def test_windows_refuses_a_removed_account(
    fake_windows: list[tuple[list[str] | None, dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account that is gone starts nothing, and the user sees why."""
    monkeypatch.setattr(host_login, "find_cli", lambda name: r"C:\x\claude.exe")
    with pytest.raises(host_login.LoginError, match="removed"):
        await host_login._start_account(host_login._Session("claude-code@gone"))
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


# The sign-in command of the prompt tests: it shows its arguments and the length of its input only.
_SHOW = "import sys; print('args', sys.argv[1:], 'input', 0 if sys.stdin.isatty() else len(sys.stdin.read()))"


@pytest.mark.parametrize(
    "real_system",
    [
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("unix", marks=pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")),
    ],
)
@pytest.mark.parametrize(
    ("vendor", "method_id", "typed", "shown", "code"),
    [
        ("codex-cli", "api-key", "fake-key-123", "args ['x'] input 12", 0),
        ("codex-cli", "api-key", "", "No key.", 1),
        (
            "copilot",
            "enterprise",
            " https://Acme.GHE.com/x ",
            "args ['x', '--host', 'https://acme.ghe.com'] input 0",
            0,
        ),
        ("copilot", "enterprise", "ghe.com.evil.test", "Not a ghe.com address.", 1),
    ],
)
async def test_windows_prompts(
    real_system: str, vendor: str, method_id: str, typed: str, shown: str, code: int
) -> None:
    """The Python prompts of Windows give the key by input only, never show it, and check the host.

    Args:
        real_system: The system of this case.
        vendor: The provider.
        method_id: The sign-in method.
        typed: What the user types.
        shown: The text that the terminal then shows.
        code: The exit code.
    """
    method = host_login._built_in_method(vendor, method_id)
    argv = host_login._windows_command([sys.executable, "-c", _SHOW, "x"], "", method)
    session = host_login._Session(vendor)
    session.start(host_login.shell_env(), argv=argv)
    try:
        for _ in range(600):
            if "): " in session.raw:
                break
            await asyncio.sleep(0.05)
        session.write(f"{typed}\r")
        for _ in range(600):
            if session.status != "running":
                break
            await asyncio.sleep(0.05)
        assert shown in session.raw
        assert session.exit_code == code
        assert "fake-key" not in session.output
    finally:
        await asyncio.to_thread(session.kill)


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
async def test_real_windows_sign_in_runs_the_command_itself(fake_cli: str) -> None:
    """On real Windows the fake CLI runs in the terminal, gets the answer, and its code ends the sign-in."""
    await host_login.start(fake_cli)
    found = await _wait(fake_cli, lambda s: _shown(fake_cli, "Type yes"), 60)
    assert (found["status"], found["user_code"]) == ("running", "ABCD-EFGH")
    host_login.write(fake_cli, "yes\r")
    found = await _wait(fake_cli, lambda s: s["status"] != "running", 30)
    assert (found["status"], found["exit_code"]) == ("done", 0)
