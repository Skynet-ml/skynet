"""Tests for the check that a run's CLI passes before the run starts."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from core.local import cli_session, run_clis
from core.local.chat_providers import antigravity_sign_in, registry
from core.local.cli_accounts import AccountError
from core.models.blackbox import CliSetup

_ALL_OFF = CliSetup(instructions=False, skills=False, hooks=False, mcp_servers=False)
_ONE_SERVER_OFF = CliSetup(mcp_servers_off=["docs"])


def _list_one(
    monkeypatch: pytest.MonkeyPatch, cli: str, rows: list[dict[str, Any]], signed_out: list[dict[str, str]]
) -> list[str | None]:
    """Show one installed CLI, and answer each listing with the given rows.

    Args:
        monkeypatch: Replaces the providers and the listing.
        cli: The CLI.
        rows: The model rows; the test can change them.
        signed_out: The signed-out providers; the test can change them.

    Returns:
        The provider that each listing asked for.
    """
    asked: list[str | None] = []

    async def providers() -> list[dict[str, Any]]:
        """Return the one CLI.

        Returns:
            The one provider.
        """
        return [{"id": cli, "label": cli, "name": cli, "installed": True, "enabled": True}]

    async def listing(**options: Any) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Record the listing and answer it.

        Args:
            options: The listing's options.

        Returns:
            The rows and the signed-out providers.
        """
        asked.append(options["provider_id"])
        return list(rows), list(signed_out)

    monkeypatch.setattr(registry, "provider_list", providers)
    monkeypatch.setattr(registry, "host_cli_listing", listing)
    return asked


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show each CLI as installed and signed in, and start none.

    Args:
        monkeypatch: Replaces the providers and the sign-in check.
    """
    fakes = {
        name: SimpleNamespace(label=provider.label, available=lambda: True)
        for name, provider in registry.PROVIDERS.items()
    }
    monkeypatch.setattr(registry, "PROVIDERS", fakes)
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: True)
    # A remembered Muse sign-in must not reach the real state folder.
    monkeypatch.setattr(run_clis.settings, "local_state_dir", None)
    monkeypatch.setattr(run_clis, "_listed_sign_ins", {})
    monkeypatch.setattr(run_clis, "_sign_ins_ended", {})
    monkeypatch.setattr(run_clis, "_with_models", set())


@pytest.mark.parametrize(
    ("cli", "setup", "parts"),
    [
        ("claude-code", _ALL_OFF, None),
        ("claude-code", _ONE_SERVER_OFF, None),
        ("codex-cli", _ALL_OFF, "the global instructions"),
        ("codex-cli", _ONE_SERVER_OFF, None),
        ("pi", _ALL_OFF, None),
        ("pi", _ONE_SERVER_OFF, "single MCP servers"),
        ("opencode", _ALL_OFF, "the global instructions and skills and hooks and MCP servers"),
        ("acp:any-agent", CliSetup(hooks=False), "hooks"),
        ("opencode", CliSetup(), None),
        ("opencode", None, None),
    ],
)
def test_a_part_that_the_cli_cannot_turn_off_is_refused(cli: str, setup: CliSetup | None, parts: str | None) -> None:
    """The user hears which part stays on; Skynet never starts the run with it on in silence.

    Args:
        cli: The CLI.
        setup: The run's setup.
        parts: The parts in the message, or ``None`` when the CLI can leave them out.
    """
    problem = run_clis.cli_problem(cli, setup)
    if parts is None:
        assert problem is None
    else:
        assert problem is not None
        assert f" cannot turn off {parts} for one run." in problem


def test_a_cli_that_cannot_work_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown, missing or signed-out CLI, or a broken account, stops the run before it starts.

    Args:
        monkeypatch: Breaks the CLI in each of the ways.
    """
    assert run_clis.cli_problem("no-such-cli") == "Skynet does not know the CLI no-such-cli."
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: False)
    assert "Sign in to " in (run_clis.cli_problem("codex-cli") or "")

    def broken(_provider_id: str) -> bool:
        """Fail as an account whose folder is gone.

        Args:
            _provider_id: Unused.

        Raises:
            AccountError: Always.
        """
        raise AccountError("removed", "gone")

    monkeypatch.setattr(cli_session, "chat_sign_in", broken)
    assert "account of your chats" in (run_clis.cli_problem("codex-cli") or "")
    monkeypatch.setitem(registry.PROVIDERS, "pi", SimpleNamespace(label="Pi", available=lambda: False))
    assert run_clis.cli_problem("pi") == "Pi is not installed on this computer."


def test_a_broken_version_is_refused_before_the_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run on a CLI version that cannot work stops with the version message.

    Args:
        monkeypatch: Gives the CLI a broken version and no sign-in.
    """
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: False)
    monkeypatch.setattr(run_clis.cli_update, "broken_problem", lambda provider_id: f"{provider_id} is too old.")
    assert run_clis.cli_problem("codex-cli") == "codex-cli is too old."


@pytest.mark.parametrize(
    ("kind", "has_key", "refused"),
    [("agent-platform", False, True), ("agent-platform", True, False), ("oauth-business", False, False)],
)
def test_a_google_cloud_login_without_a_key_is_refused(
    monkeypatch: pytest.MonkeyPatch, kind: str, has_key: bool, refused: bool
) -> None:
    """The check before a run says that it needs an API key.

    Args:
        monkeypatch: Sets the sign-in type of Antigravity.
        kind: The sign-in type.
        has_key: Whether an API key is saved.
        refused: Whether the run refuses the CLI.
    """
    method = antigravity_sign_in.Method(kind, "project", "global", has_key)
    monkeypatch.setattr(antigravity_sign_in, "sign_in_method", lambda: method)
    problem = run_clis.cli_problem("antigravity")
    assert ("Add an API key" in (problem or "")) is refused
    assert run_clis.cloud_login_problem("claude-code") is None


@pytest.mark.parametrize(
    ("code", "printed", "answer"),
    [
        (0, '{"accountType":"Social","email":"a@b.c"}\n', True),
        (1, '{"account": null}\n', False),
        (1, "network error", None),
        (None, "", None),
    ],
)
def test_kiro_says_itself_whether_it_is_signed_in(
    monkeypatch: pytest.MonkeyPatch, code: int | None, printed: str, answer: bool | None
) -> None:
    """Only Kiro's own "no account" counts as signed out, and one answer serves until a sign-in changes.

    Args:
        monkeypatch: Replaces the Kiro program.
        code: The exit code, or ``None`` for a command that takes too long.
        printed: What Kiro prints.
        answer: The expected answer.
    """
    monkeypatch.undo()
    calls: list[tuple[list[str], dict[str, str]]] = []

    def run(argv: list[str], *, env: dict[str, str], **_options: Any) -> subprocess.CompletedProcess[str]:
        """Record the command and end it.

        Args:
            argv: The command.
            env: Its environment.
            _options: The other options.

        Returns:
            The ended command.
        """
        calls.append((argv, env))
        if code is None:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, code, printed, "")

    monkeypatch.setattr(cli_session, "IS_WINDOWS", False)
    monkeypatch.setattr(cli_session, "find_cli", lambda _name: "/fake/kiro-cli")
    monkeypatch.setattr(cli_session, "shell_env", lambda extra, provider_id: extra)
    monkeypatch.setattr(cli_session, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": run}))
    monkeypatch.setattr(cli_session, "_kiro_answers", [])
    clock = [100.0]
    monkeypatch.setattr(cli_session, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    assert [cli_session.chat_sign_in("kiro") for _ in range(2)] == [answer, answer]
    assert calls == [(["/fake/kiro-cli", "whoami", "--format", "json"], {"KIRO_NO_AUTO_UPDATE": "1"})]
    cli_session.forget()
    cli_session.chat_sign_in("kiro")
    assert len(calls) == 2
    # The user can sign in in another terminal, so only "signed in" stays for a minute.
    clock[0] += 5
    cli_session.chat_sign_in("kiro")
    assert len(calls) == (2 if answer else 3)


async def test_a_sign_in_that_ended_well_replaces_an_old_signed_out_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Muse never says whether it is signed in, so no listing makes it signed out, and its last sign-in counts.

    Args:
        monkeypatch: Replaces the listing.
    """
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: None)
    signed_out: list[dict[str, str]] = [{"provider": "muse"}]

    async def providers() -> list[dict[str, Any]]:
        """Return Muse only.

        Returns:
            The one provider.
        """
        return [{"id": "muse", "label": "Muse", "name": "Muse", "installed": True, "enabled": True}]

    async def listing(**_options: Any) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Return no models.

        Args:
            _options: The listing's options.

        Returns:
            No rows, and the signed-out providers.
        """
        return [], signed_out

    monkeypatch.setattr(registry, "provider_list", providers)
    monkeypatch.setattr(registry, "host_cli_listing", listing)
    assert (await run_clis.run_cli_list())[0]["signed_in"] is None
    signed_out.clear()
    assert (await run_clis.run_cli_list())[0]["signed_in"] is None
    run_clis.remember_sign_in("muse")
    assert (await run_clis.run_cli_list())[0]["signed_in"] is True
    assert run_clis.cli_problem("muse") is None


def _model(cli: str) -> dict[str, Any]:
    """Return one model row.

    Args:
        cli: The CLI.

    Returns:
        The row.
    """
    return {"provider": cli, "value": f"{cli}/one", "label": "One", "capabilities": [], "reasoning_efforts": []}


async def test_muse_is_ready_after_a_restart_by_its_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Muse has no sign-in answer: its models make it ready, and only a completed sign-in makes it signed in.

    Args:
        monkeypatch: Replaces the listing.
    """
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: None)
    rows: list[dict[str, Any]] = []
    asked = _list_one(monkeypatch, "muse", rows, [])
    assert await run_clis.sign_in_state("muse") == {"signed_in": None, "ready": False, "sign_out": True}
    rows.append(_model("muse"))
    assert await run_clis.sign_in_state("muse") == {"signed_in": None, "ready": True, "sign_out": True}
    assert await run_clis.sign_in_state("muse") == {"signed_in": None, "ready": True, "sign_out": True}
    assert asked == ["muse", "muse"]
    run_clis.remember_sign_in("muse")
    assert await run_clis.sign_in_state("muse") == {"signed_in": True, "ready": True, "sign_out": True}


async def test_a_cli_run_offers_ultra_when_its_model_reports_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run form lists the levels that the CLI's models report, weakest first.

    Args:
        monkeypatch: Replaces the listing.
    """
    row = _model("codex-cli") | {"capabilities": ["effort"], "reasoning_efforts": ["ultra", "low", "max"]}
    _list_one(monkeypatch, "codex-cli", [row], [])
    assert (await run_clis.run_cli_list())[0]["efforts"] == ["low", "max", "ultra"]


async def test_the_clis_own_answer_wins_over_a_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every screen shows Kiro's own answer, also when a model listing says signed out.

    Args:
        monkeypatch: Replaces the listing.
    """
    _list_one(monkeypatch, "kiro", [], [{"provider": "kiro"}])
    assert (await run_clis.run_cli_list())[0]["signed_in"] is True
    assert await run_clis.sign_in_state("kiro") == {"signed_in": True, "ready": True, "sign_out": True}


async def test_a_listing_from_before_a_sign_in_does_not_undo_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow listing that started before the sign-in ended has an old answer; a later one counts.

    Args:
        monkeypatch: Replaces the listing.
    """
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: None)
    _list_one(monkeypatch, "copilot", [], [])

    async def slow(**_options: Any) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """End a sign-in while the listing runs.

        Args:
            _options: The listing's options.

        Returns:
            The answer from before the sign-in.
        """
        run_clis.remember_sign_in("copilot")
        return [], [{"provider": "copilot"}]

    monkeypatch.setattr(registry, "host_cli_listing", slow)
    assert (await run_clis.run_cli_list())[0]["signed_in"] is True
    _list_one(monkeypatch, "copilot", [], [{"provider": "copilot"}])
    assert (await run_clis.run_cli_list())[0]["signed_in"] is False


async def test_a_signed_out_kiro_is_not_started_for_its_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """A signed-out Kiro can open a browser when it lists its models, so its own answer comes first.

    Args:
        monkeypatch: Sets Kiro's answer.
    """

    def start() -> None:
        """Fail, because the listing must not start Kiro."""
        raise AssertionError("Kiro started")

    kiro: Any = SimpleNamespace(provider_id="kiro", label="Kiro", available=lambda: True, list_models=start)
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: False)
    assert await registry._rows(kiro) == ([], True)
