"""Tests for the sign-out of the CLIs with one account, and of Pi's, OpenCode's and fx's own account. No CLI runs."""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import settings
from core.local import cli_accounts, cli_session, cli_settings, cli_sign_out, host_login_flows, run_clis
from core.local.chat_providers import acp_registry, antigravity_sign_in, kept_clis, registry
from core.local.chat_providers.acp import AcpError
from core.local.t3.client import T3DisconnectedError, T3EngineError


@pytest.fixture(autouse=True)
def stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Use a temp state folder, find no real CLI, and record each stop of the kept CLIs.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The provider of each stop.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(cli_sign_out, "find_cli", lambda name: f"/fake/{name}")
    monkeypatch.setattr(cli_accounts, "find_cli", lambda name: f"/fake/{name}")
    monkeypatch.setattr(run_clis, "_listed_sign_ins", {})
    monkeypatch.setattr(run_clis, "_sign_outs_ended", {})
    stops: list[str] = []

    async def stop(provider_id: str, account: str = "") -> None:
        """Record a stop.

        Args:
            provider_id: The provider.
            account: The account's folder.
        """
        stops.append(provider_id)

    monkeypatch.setattr(kept_clis, "stop_provider", stop)
    return stops


def _fake_run(monkeypatch: pytest.MonkeyPatch, code: int, stderr: str = "") -> list[list[str]]:
    """Replace every command with one answer.

    Args:
        monkeypatch: The patcher.
        code: The exit code.
        stderr: The error output.

    Returns:
        The arguments of each command, without the program.
    """
    ran: list[list[str]] = []

    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        """Record a command.

        Args:
            argv: The command.
            _options: Its options.

        Returns:
            The answer.
        """
        ran.append(argv[1:])
        return subprocess.CompletedProcess(argv, code, "", stderr)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(cli_accounts, "run_on_windows", lambda argv, *_args: run(argv))
    monkeypatch.setattr(cli_sign_out, "run_on_windows", lambda argv, *_args: run(argv))
    return ran


async def test_muse_runs_its_logout_and_stops_its_processes(
    monkeypatch: pytest.MonkeyPatch, stopped: list[str]
) -> None:
    """The vendor's command runs, and the kept CLI stops before and after it.

    Args:
        monkeypatch: The patcher.
        stopped: The stops.
    """
    monkeypatch.delenv("META_API_KEY", raising=False)
    ran = _fake_run(monkeypatch, 0)
    await cli_sign_out.sign_out("muse")
    assert ran == [["logout"]]
    assert stopped == ["muse", "muse"]


async def test_a_failed_logout_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """An exit code that is not 0 is no sign-out.

    Args:
        monkeypatch: The patcher.
    """
    _fake_run(monkeypatch, 1)
    with pytest.raises(cli_sign_out.SignOutError):
        await cli_sign_out.sign_out("muse")


async def test_kiro_must_say_that_it_is_signed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Kiro that is still signed in after its logout refuses.

    Args:
        monkeypatch: The patcher.
    """
    _fake_run(monkeypatch, 0)
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: True)
    with pytest.raises(cli_sign_out.SignOutError):
        await cli_sign_out.sign_out("kiro")
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: False)
    await cli_sign_out.sign_out("kiro")


async def test_an_acp_agent_has_no_sign_out(stopped: list[str]) -> None:
    """Nothing runs and nothing stops.

    Args:
        stopped: The stops.
    """
    assert cli_sign_out.can_sign_out("acp:some-agent") is False
    with pytest.raises(cli_sign_out.SignOutError):
        await cli_sign_out.sign_out("acp:some-agent")
    assert stopped == []


@pytest.mark.parametrize(("auth_type", "signs_out"), [("user", True), ("gh-cli", False)])
async def test_copilot_removes_only_its_own_login(
    monkeypatch: pytest.MonkeyPatch, auth_type: str, signs_out: bool
) -> None:
    """A login of the GitHub CLI stays.

    Args:
        monkeypatch: The patcher.
        auth_type: Whose login Copilot uses.
        signs_out: Whether it can be removed.
    """
    asked: list[str] = []

    class Rpc:
        """A fake headless runtime."""

        def __init__(self, _proc: Any, framed: bool) -> None:
            """Start nothing.

            Args:
                _proc: The process.
                framed: The framing.
            """

        async def request(self, method: str, _params: dict[str, Any]) -> Any:
            """Answer a request.

            Args:
                method: The method.
                _params: Its parameters.

            Returns:
                The answer.
            """
            asked.append(method)
            return {"isAuthenticated": True, "authType": auth_type} if method == "auth.getStatus" else True

        async def close(self) -> None:
            """Close nothing."""

    async def nothing(*_args: Any) -> None:
        """Start and stop no process.

        Args:
            _args: Ignored.
        """

    monkeypatch.setattr(host_login_flows, "_spawn", nothing)
    monkeypatch.setattr(host_login_flows, "_stop", nothing)
    monkeypatch.setattr(host_login_flows, "_Rpc", Rpc)
    with contextlib.nullcontext() if signs_out else pytest.raises(cli_sign_out.SignOutError):
        await cli_sign_out.sign_out("copilot")
    assert ("account.logoutCurrent" in asked) is signs_out


@pytest.mark.parametrize(("left", "signs_out"), [("none", True), ("anthropic", False)])
async def test_the_own_account_of_pi_must_keep_nothing(
    monkeypatch: pytest.MonkeyPatch, left: str, signs_out: bool
) -> None:
    """Pi's own list of stored sign-ins decides, not the exit code of the logout.

    Args:
        monkeypatch: The patcher.
        left: What Pi still lists.
        signs_out: Whether the sign-out passes.
    """
    ran = _fake_run(monkeypatch, 1, f"Stored credentials: {left}")
    with contextlib.nullcontext() if signs_out else pytest.raises(cli_sign_out.SignOutError):
        await cli_sign_out.sign_out("pi")
    assert ran
    assert all(args[:2] == ["auth", "logout"] for args in ran)


@pytest.mark.parametrize("provider_id", ["pi", "opencode", "fx", "muse", "kiro", "copilot"])
def test_these_clis_offer_a_sign_out(provider_id: str) -> None:
    """Each has a vendor sign-out.

    Args:
        provider_id: The CLI.
    """
    assert cli_sign_out.can_sign_out(provider_id) is True


@pytest.mark.parametrize(("kind", "offered"), [("oauth-personal", True), ("gemini-api-key", False)])
def test_antigravity_offers_a_sign_out_only_for_a_google_sign_in(
    monkeypatch: pytest.MonkeyPatch, kind: str, offered: bool
) -> None:
    """A saved key is not a sign-in that a sign-out ends.

    Args:
        monkeypatch: The patcher.
        kind: The sign-in type.
        offered: Whether a sign-out is offered.
    """
    monkeypatch.setattr(antigravity_sign_in, "sign_in_method", lambda: SimpleNamespace(kind=kind))
    monkeypatch.setattr(cli_session, "ready", lambda *_args, **_options: True)
    assert cli_sign_out.can_sign_out("antigravity") is offered


def test_the_muse_mark_survives_a_restart_and_goes_at_sign_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the mark is left after a restart of the backend.

    Args:
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: None)
    run_clis.remember_sign_in("muse")
    run_clis._listed_sign_ins.clear()
    assert run_clis.sign_in_status("muse") is True
    run_clis.forget_sign_in("muse")
    run_clis._listed_sign_ins.clear()
    assert run_clis.sign_in_status("muse") is None


@pytest.mark.parametrize("refuses", [False, True])
async def test_an_agent_that_takes_logout_gets_it_without_a_new_sign_in(
    monkeypatch: pytest.MonkeyPatch, refuses: bool
) -> None:
    """The start sends no ``authenticate``; a refused logout keeps the saved keys.

    Args:
        monkeypatch: The patcher.
        refuses: Whether the agent refuses.
    """
    seen: list[Any] = []

    class Agent:
        """An agent's session."""

        auth_method: str | None = "browser"

        async def _start(self, _cwd: Path, _env: dict[str, str]) -> None:
            """Record the sign-in method of the start."""
            seen.append(self.auth_method)

        async def _request(self, method: str, _params: dict[str, Any], _wait: float | None = None) -> None:
            """Record a request.

            Args:
                method: The method.
            """
            seen.append(method)
            if refuses:
                raise AcpError("no")

        async def close(self) -> None:
            """Record the close."""
            seen.append("closed")

    cleared: list[str] = []
    monkeypatch.setattr(cli_settings, "clear_keys", cleared.append)
    monkeypatch.setitem(registry.PROVIDERS, "acp:fake", SimpleNamespace(_session_class=Agent))
    assert cli_sign_out.can_sign_out("acp:fake") is False
    monkeypatch.setattr(acp_registry, "LOGOUT_AGENTS", {"acp:fake"})
    with pytest.raises(cli_sign_out.SignOutError) if refuses else contextlib.nullcontext():
        await cli_sign_out.sign_out("acp:fake")
    assert seen == [None, "logout", "closed"]
    assert cleared == ([] if refuses else ["acp:fake"])


async def test_an_agent_with_saved_keys_only_loses_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """No process starts when Skynet's keys are the only sign-in.

    Args:
        monkeypatch: The patcher.
    """
    cleared: list[str] = []
    monkeypatch.setattr(cli_settings, "has_keys", lambda provider_id: provider_id == "acp:fake")
    monkeypatch.setattr(cli_settings, "clear_keys", cleared.append)
    await cli_sign_out.sign_out("acp:fake")
    assert cleared == ["acp:fake"]


class _Engine:
    """A chat engine with one registry agent."""

    def __init__(self, *, can: bool, error: T3EngineError | None = None) -> None:
        """Store the answers.

        Args:
            can: Whether the agent takes ``logout``.
            error: The error of the sign-out.
        """
        self.can, self.error = can, error
        self.calls: list[tuple[str, ...]] = []

    def client(self) -> _Engine:
        """Return the client, which is this object."""
        return self

    async def call(self, *args: str) -> Any:
        """Answer a call.

        Args:
            *args: The group, the method and the account.

        Returns:
            The accounts for a list.

        Raises:
            T3EngineError: When the fake refuses the sign-out.
        """
        self.calls.append(args)
        if args[1] == "list":
            return [{"account": "codex", "canSignOut": True}, {"account": "acp-fake", "canSignOut": self.can}]
        if self.error:
            raise self.error
        return None


async def test_the_engine_signs_out_a_registry_agent(monkeypatch: pytest.MonkeyPatch, stopped: list[str]) -> None:
    """The engine knows that the agent takes ``logout``, also when no process of Skynet asked it before.

    Args:
        monkeypatch: The patcher.
        stopped: The stops.
    """
    cleared: list[str] = []
    monkeypatch.setattr(cli_settings, "clear_keys", cleared.append)
    engine = _Engine(can=True)
    monkeypatch.setattr(cli_sign_out, "get_engine", lambda: engine)
    assert await cli_sign_out.engine_can_sign_out("acp:fake") is True
    assert await cli_sign_out.engine_can_sign_out("acp:other") is False
    assert await cli_sign_out.engine_can_sign_out("codex-cli") is False
    await cli_sign_out.sign_out("acp:fake")
    assert engine.calls[-1] == ("providers", "signOut", "acp-fake")
    assert (cleared, stopped) == (["acp:fake"], ["acp:fake", "acp:fake"])


@pytest.mark.parametrize("error", [T3EngineError("refused", "raw text"), T3DisconnectedError("disconnected", "gone")])
async def test_a_failed_engine_sign_out_keeps_the_keys(monkeypatch: pytest.MonkeyPatch, error: T3EngineError) -> None:
    """The user gets a fixed text, not the engine's, and the saved keys stay.

    Args:
        monkeypatch: The patcher.
        error: The engine's error.
    """
    cleared: list[str] = []
    monkeypatch.setattr(cli_settings, "clear_keys", cleared.append)
    engine = _Engine(can=True, error=error)
    monkeypatch.setattr(cli_sign_out, "get_engine", lambda: engine)
    with pytest.raises(cli_sign_out.SignOutError) as caught:
        await cli_sign_out.sign_out("acp:fake")
    assert error.message not in str(caught.value)
    assert cleared == []


async def test_the_sign_in_state_offers_the_engines_sign_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings row reads the engine's answer; an agent that takes no ``logout`` gets no button.

    Args:
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(run_clis, "sign_in_status", lambda _provider_id: True)
    for can in (True, False):
        engine = _Engine(can=can)
        monkeypatch.setattr(cli_sign_out, "get_engine", lambda engine=engine: engine)
        assert (await run_clis.sign_in_state("acp:fake"))["sign_out"] is can


async def test_the_account_is_off_in_the_engine_while_the_cli_signs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI of the engine could write its login again after the command."""
    order: list[str] = []

    @contextlib.asynccontextmanager
    async def held_off(provider_id: str) -> AsyncGenerator[None]:
        """Record the start and the end.

        Args:
            provider_id: The provider.

        Yields:
            Nothing.
        """
        order.append(f"off {provider_id}")
        yield
        order.append("on")

    monkeypatch.setattr(cli_sign_out.engine_accounts, "held_off", held_off)
    monkeypatch.setattr(cli_sign_out, "_command", lambda _provider: order.append("command"))
    await cli_sign_out.sign_out("muse")
    assert order == ["off muse", "command", "on"]


class _Linux:
    """The engine in a Linux system, with one CLI."""

    def __init__(self, account: str, *, can: bool = True, ends: str = "signed_out") -> None:
        """Store the answers.

        Args:
            account: The engine's id of the CLI's own account.
            can: Whether the engine has a sign-out for it.
            ends: The sign-in after the sign-out.
        """
        self.row = {
            "account": account,
            "installed": True,
            "status": "ready",
            "signIn": "signed_in",
            "email": None,
            "canSignOut": can,
        }
        self.ends = ends
        self.calls: list[tuple[Any, ...]] = []

    def client(self) -> _Linux:
        """Return the client, which is this object."""
        return self

    async def call(self, *args: Any) -> Any:
        """Answer a call.

        Args:
            *args: The group, the method and its arguments.

        Returns:
            The accounts for a list.
        """
        self.calls.append(args[1:])
        if args[1] == "list":
            return [self.row]
        if args[1] == "signOut":
            self.row = {**self.row, "signIn": self.ends}
        return None


@pytest.fixture
def no_windows_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the engine in WSL, and fail on each path to a CLI of Windows.

    Args:
        monkeypatch: The patcher.
    """

    async def no_sync(_client: Any) -> None:
        """Skip the save of the accounts."""

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Fail the test."""
        pytest.fail("the CLI of Windows was used")

    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(cli_sign_out.engine_accounts, "sync", no_sync)
    for name in ("_command", "_copilot", "_antigravity", "_own_account", "_acp", "can_sign_out"):
        monkeypatch.setattr(cli_sign_out, name, refuse)
    monkeypatch.setattr(run_clis, "sign_in_status", refuse)
    monkeypatch.setattr(run_clis, "run_cli_list", refuse)


@pytest.mark.usefixtures("no_windows_cli")
@pytest.mark.parametrize(
    ("provider", "account"),
    [("claude-code", "claudeAgent"), ("kiro", "kiro"), ("pi", "pi"), ("copilot", "githubCopilot")],
)
async def test_only_the_engine_in_wsl_signs_a_cli_out(
    monkeypatch: pytest.MonkeyPatch, provider: str, account: str
) -> None:
    """The CLI of Windows is another sign-in, which must stay.

    Args:
        monkeypatch: The patcher.
        provider: The provider.
        account: The engine's id of it.
    """
    engine = _Linux(account)
    monkeypatch.setattr(cli_sign_out, "get_engine", lambda: engine)
    monkeypatch.setattr(run_clis, "get_engine", lambda: engine)
    assert await run_clis.sign_in_state(provider) == {"signed_in": True, "ready": True, "sign_out": True}
    await cli_sign_out.sign_out(provider)
    assert ("signOut", account) in engine.calls
    assert await run_clis.sign_in_state(provider) == {"signed_in": False, "ready": False, "sign_out": True}


@pytest.mark.usefixtures("no_windows_cli")
@pytest.mark.parametrize(("can", "ends", "text"), [(False, "signed_out", "Linux"), (True, "signed_in", "did not work")])
async def test_a_sign_out_that_the_engine_in_wsl_cannot_do_is_refused(
    monkeypatch: pytest.MonkeyPatch, can: bool, ends: str, text: str
) -> None:
    """No sign-out in the engine, and a sign-in that stays, are both an error for the user.

    Args:
        monkeypatch: The patcher.
        can: Whether the engine has a sign-out.
        ends: The sign-in after it.
        text: A part of the reason.
    """
    engine = _Linux("muse", can=can, ends=ends)
    monkeypatch.setattr(cli_sign_out, "get_engine", lambda: engine)
    with pytest.raises(cli_sign_out.SignOutError, match=text):
        await cli_sign_out.sign_out("muse")
    assert (("signOut", "muse") in engine.calls) is can


@pytest.mark.usefixtures("no_windows_cli")
async def test_a_registry_agent_in_wsl_also_loses_its_saved_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skynet gives the keys to the engine, so they would sign the agent in again.

    Args:
        monkeypatch: The patcher.
    """
    cleared: list[str] = []
    monkeypatch.setattr(cli_settings, "clear_keys", cleared.append)
    monkeypatch.setattr(cli_sign_out, "get_engine", lambda: _Linux("acp-fake"))
    await cli_sign_out.sign_out("acp:fake")
    assert cleared == ["acp:fake"]


@pytest.mark.usefixtures("no_windows_cli")
async def test_a_cli_in_wsl_that_tells_no_sign_in_is_ready_when_it_works(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI without a sign-in answer is ready by its state, and a CLI that the engine lacks is not.

    Args:
        monkeypatch: The patcher.
    """
    engine = _Linux("muse", can=False)
    monkeypatch.setattr(run_clis, "get_engine", lambda: engine)
    engine.row["signIn"] = "unknown"
    assert await run_clis.sign_in_state("muse") == {"signed_in": None, "ready": True, "sign_out": False}
    engine.row["installed"] = False
    assert await run_clis.sign_in_state("muse") == {"signed_in": None, "ready": False, "sign_out": False}
    assert await run_clis.sign_in_state("pi") == {"signed_in": None, "ready": False, "sign_out": False}
