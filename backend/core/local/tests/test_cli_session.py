"""Check which sign-in a local run uses, and what a sign-out in Skynet leaves on the Mac."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.local import cli_accounts, cli_login_folders, cli_session
from core.local.cli_accounts import FIRST, AccountError

_LOCAL: Any = SimpleNamespace(local_mode=True, local_state_dir="/state", local_sandbox_provider="apple_container")
_HOSTED: Any = SimpleNamespace(local_mode=False, local_state_dir=None, local_sandbox_provider="docker")


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Give the test a Mac whose accounts and sign-ins it chooses.

    Args:
        monkeypatch: Pytest patching helper.

    Returns:
        A function that takes the default account and the ids of the signed-in accounts.
    """

    def set_up(default: str, signed_in: set[str]) -> None:
        """Replace the account list and the two sign-in checks.

        Args:
            default: The account that new chats use.
            signed_in: The accounts with a sign-in.
        """
        monkeypatch.setattr(cli_session, "_default_account", lambda _cli: SimpleNamespace(id=default))
        monkeypatch.setattr(cli_accounts, "folder_env", lambda _provider, account_id: {"ACCOUNT": account_id})
        monkeypatch.setattr(cli_session, "mac_signed_in", lambda folder: folder["ACCOUNT"] in signed_in)
        monkeypatch.setattr(cli_session, "_codex_signed_in", lambda account_id: account_id in signed_in)
        monkeypatch.setattr(cli_login_folders, "signing_in", lambda _cli: False)

    return set_up


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize(
    ("default", "signed_in", "first_account", "expected"),
    [
        (FIRST, {FIRST}, False, True),
        (FIRST, set(), False, None),
        ("work", {"work"}, False, True),
        # The run must not move to the first account, which can belong to another person or plan.
        ("work", {FIRST}, False, False),
        ("work", {FIRST}, True, True),
        ("work", {"work"}, True, None),
    ],
)
def test_a_run_uses_only_the_account_that_the_chats_use(
    mac: Callable[..., None], cli: Any, default: str, signed_in: set[str], first_account: bool, expected: bool | None
) -> None:
    """A signed-out default account stops the run; it never falls back to another account.

    Args:
        mac: Sets the accounts of the Mac.
        cli: The CLI.
        default: The account that new chats use.
        signed_in: The accounts with a sign-in.
        first_account: Ask about the CLI's own account.
        expected: The answer.
    """
    mac(default, signed_in)
    assert cli_session.ready(cli, _LOCAL, first_account=first_account) is expected
    assert cli_session.ready(cli, _HOSTED, first_account=first_account) is None


@pytest.mark.parametrize(("reason", "expected"), [("not_installed", None), ("paused", False), ("unreadable", False)])
def test_an_account_that_cannot_be_used_stops_the_run(
    mac: Callable[..., None], monkeypatch: pytest.MonkeyPatch, reason: str, expected: bool | None
) -> None:
    """Only a missing CLI lets the run look for the login made in Skynet.

    Args:
        mac: Sets the accounts of the Mac.
        monkeypatch: Pytest patching helper.
        reason: Why the account cannot be used.
        expected: The answer.
    """
    mac(FIRST, {FIRST})

    def fail(_cli: str) -> None:
        """Refuse the account."""
        raise AccountError(reason)

    monkeypatch.setattr(cli_session, "_default_account", fail)
    assert cli_session.ready("codex", _LOCAL) is expected


def test_the_state_for_runs_never_shows_the_login_of_another_account(mac: Callable[..., None]) -> None:
    """A signed-out default account reads as signed out, although Skynet's own login exists.

    Args:
        mac: Sets the accounts of the Mac.
    """

    def read(_cli: Any, _settings: Any) -> dict[str, str]:
        """Report a login made in Skynet."""
        return {"status": "signed_in"}

    mac("work", {FIRST})
    assert cli_session.login_folder_state("codex", _LOCAL, read, runs=True) == {"status": "signed_out"}
    assert cli_session.login_folder_state("codex", _LOCAL, read, runs=False) == {"status": "signed_in", "source": "mac"}
    mac(FIRST, set())
    assert cli_session.login_folder_state("codex", _LOCAL, read, runs=True) == {"status": "signed_in"}


def test_a_sign_out_says_that_the_cli_on_the_mac_is_still_signed_in(mac: Callable[..., None]) -> None:
    """The answer tells the user when chats and runs can still use the Mac's own sign-in.

    Args:
        mac: Sets the accounts of the Mac.
    """

    def sign_out(_cli: Any, _settings: Any) -> dict[str, str]:
        """Report a cleared login."""
        return {"status": "signed_out"}

    mac(FIRST, {FIRST})
    assert cli_session.sign_out_state("codex", _LOCAL, sign_out) == {"status": "mac_signed_in"}
    mac(FIRST, set())
    assert cli_session.sign_out_state("codex", _LOCAL, sign_out) == {"status": "signed_out"}


def test_an_antigravity_sign_out_removes_every_token_of_the_chats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A sign-out with no login for runs deletes the chats' tokens and is not an error.

    Args:
        monkeypatch: Pytest patching helper.
        tmp_path: The profile folder.
    """
    for name in (cli_session._AGY_MARKER, *cli_session._AGY_TOKENS):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("fake", encoding="utf-8")
    monkeypatch.setattr(cli_session, "_agy_data", lambda: tmp_path)
    monkeypatch.setattr(cli_session, "_agy_ready", lambda: None)
    monkeypatch.setattr(cli_login_folders, "uses_login_folder", lambda *_args: False)
    answer = cli_session.sign_out_state("antigravity", _LOCAL, lambda *_args: {"status": "error"})
    assert answer == {"status": "signed_out"}
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]
