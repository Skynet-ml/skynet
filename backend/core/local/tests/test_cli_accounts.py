"""Tests for the named accounts of Claude Code and Codex, with a fake CLI and a temporary HOME."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest

from core.config import settings
from core.local import cli_accounts, host_login
from core.local.chat_providers import kept_clis, registry
from core.local.cli_accounts import FIRST, AccountError
from core.platform_compat import IS_WINDOWS

# Records the account folder, the arguments and the token of each call, and keeps a sign-in as a marker file.
_FAKE_CLI = """#!/bin/sh
folder="${CLAUDE_CONFIG_DIR:-${CODEX_HOME:-$HOME/first}}"
echo "$folder|$*|${CLAUDE_CODE_OAUTH_TOKEN:-none}" >> "%s"
[ -f "$folder/broken" ] && exit 2
case "$*" in
  *status) [ -f "$folder/signed-in" ] || exit 1; cat "$folder/signed-in" ;;
  *logout) [ -f "$folder/stuck" ] || rm -f "$folder/signed-in" ;;
  *login) touch "$folder/signed-in" ;;
esac
"""

_BOTH = pytest.mark.parametrize("provider", ["claude-code", "codex-cli"])


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake CLI, a fake Trash and an empty state folder.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The file with one line for each call of the fake CLI.
    """
    log = tmp_path / "calls.log"
    log.touch()
    fake = tmp_path / "fake-cli"
    fake.write_text(_FAKE_CLI % log)
    fake.chmod(0o755)
    (tmp_path / "trash").mkdir()
    trash = tmp_path / "fake-trash"
    trash.write_text(f'#!/bin/sh\nmv "$1" "{tmp_path}/trash/"\n')
    trash.chmod(0o755)
    first = tmp_path / "home" / "first"
    first.mkdir(parents=True)
    (first / "signed-in").write_text("the first account")
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: str(fake))
    monkeypatch.setattr(cli_accounts, "claude_login_token", lambda _settings: None)
    monkeypatch.setattr(cli_accounts, "_TRASH_BINARY", str(trash))
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())
    return log


def _calls(log: Path) -> list[str]:
    """Return the calls of the fake CLI.

    Args:
        log: The file that ``calls`` returns.

    Returns:
        One ``folder|arguments|token`` line for each call.
    """
    return log.read_text().splitlines()


def _reason(error: pytest.ExceptionInfo[AccountError]) -> str:
    """Return the reason code of a refused change.

    Args:
        error: The caught error.

    Returns:
        The reason.
    """
    return error.value.reason


@_BOTH
def test_a_new_account_is_an_empty_private_folder(calls: Path, provider: str) -> None:
    """A new account gets its own empty folder that only the user can open, and is not the default."""
    account = cli_accounts.add(provider)
    folder = cli_accounts.folder(provider, account.id)
    assert list(folder.iterdir()) == []
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    first, added = cli_accounts.accounts(provider)
    assert (first.id, first.default, added.name, added.default) == (FIRST, True, "", False)
    assert cli_accounts.folder_env(provider, FIRST) == {}
    assert list(cli_accounts.folder_env(provider, account.id).values()) == [str(folder)]
    assert _calls(calls) == []


def test_an_account_shows_its_email_or_its_older_name(calls: Path, tmp_path: Path) -> None:
    """The email of the sign-in wins over a name from an older Skynet, and a new account has neither."""
    work = cli_accounts.add("codex-cli").id
    assert cli_accounts.find("codex-cli", work).label == ""
    listed = tmp_path / "state" / "cli-accounts" / "accounts.json"
    saved = json.loads(listed.read_text())
    [row] = [row for row in saved["codex-cli"] if row["id"] == work]
    row["name"] = "Work"
    row.pop("email", None)
    listed.write_text(json.dumps(saved))
    assert cli_accounts.find("codex-cli", work).label == "Work"
    cli_accounts.keep_email("codex-cli", work, "work@example.com")
    assert cli_accounts.find("codex-cli", work).label == "work@example.com"
    cli_accounts.keep_email("codex-cli", work, "")
    assert cli_accounts.find("codex-cli", work).label == "Work"


def test_a_cli_with_unchecked_terms_keeps_one_account(calls: Path) -> None:
    """Antigravity and the other CLIs take no second account, and a turn on them uses the first one."""
    with pytest.raises(AccountError) as error:
        cli_accounts.add("antigravity")
    assert _reason(error) == "unknown_provider"
    assert cli_accounts.choose("antigravity", "anything").id == FIRST


@pytest.mark.parametrize(
    "damage",
    [
        "{damaged",
        "[]",
        '{"codex-cli": "x"}',
        '{"codex-cli": [{"id": "%s", "name": "Work"}, {"id": "../../home", "name": "x"}]}' % ("a" * 32),
        '{"codex-cli": [{"id": "%s", "name": "Work", "default": "yes", "paused": false}]}' % ("a" * 32),
        '{"codex-cli": [{"id": "%s", "name": "Work", "default": false, "paused": null}]}' % ("a" * 32),
        None,
    ],
)
async def test_an_unreadable_list_is_an_error_and_stays(calls: Path, tmp_path: Path, damage: str | None) -> None:
    """No chat, shell or change uses a damaged list, no CLI starts, and the file keeps its bytes."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    cli_accounts.remember("codex-cli", work, chat)
    path = tmp_path / "state" / "cli-accounts" / "accounts.json"
    if damage is None:
        path.chmod(0)
    else:
        path.write_text(damage)
    uses: list[Callable[[], object]] = [
        lambda: cli_accounts.accounts("codex-cli"),
        lambda: cli_accounts.choose("codex-cli"),
        lambda: cli_accounts.choose("codex-cli", work),
        lambda: cli_accounts.choose("codex-cli", None, chat),
        lambda: cli_accounts.account_env("codex-cli"),
        lambda: cli_accounts.chat_env(chat),
        lambda: cli_accounts.add("codex-cli"),
        lambda: cli_accounts.update("codex-cli", work, default=True),
        lambda: cli_accounts.signed_in("codex-cli", work),
    ]
    for use in uses:
        with pytest.raises(AccountError) as error:
            use()
        assert _reason(error) == "unreadable"
    with pytest.raises(AccountError):
        await cli_accounts.remove("codex-cli", work)
    assert cli_accounts.added_folders("codex-cli") == []
    assert _calls(calls) == []
    if damage is not None:
        assert path.read_text() == damage
    assert len(list(path.parent.glob("codex-cli/*"))) == 1


_CHAT_DAMAGE = pytest.mark.parametrize(
    ("name", "text"),
    [
        (cli_accounts.CHOICE_FILE, "{damaged"),
        (cli_accounts.CHOICE_FILE, "[]"),
        (cli_accounts.CHOICE_FILE, '{"codex-cli": 1}'),
        ("cli-session.json", "{damaged"),
        ("cli-session.json", "[]"),
    ],
)


@_CHAT_DAMAGE
def test_a_chat_with_a_damaged_file_waits_for_a_pick(calls: Path, tmp_path: Path, name: str, text: str) -> None:
    """The chat uses no account until the user picks; the pick keeps the file, and the other CLI still waits."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    chat.mkdir()
    (chat / name).write_text(text)
    for provider in cli_accounts.VENDORS:
        with pytest.raises(AccountError) as error:
            cli_accounts.choose(provider, None, chat)
        assert _reason(error) == "chat_unreadable"
    with pytest.raises(AccountError):
        cli_accounts.chat_env(chat)
    with pytest.raises(AccountError):
        cli_accounts.copy_choices(chat, tmp_path / "fork")
    assert not (tmp_path / "fork").exists()
    assert (chat / name).read_text() == text

    assert cli_accounts.choose("codex-cli", work, chat).id == work
    assert (chat / name).read_text() == text
    cli_accounts.remember("codex-cli", work, chat)
    assert [path.read_text() for path in chat.glob("*.damaged-*.json")] == [text]
    assert cli_accounts.choose("codex-cli", None, chat).id == work
    with pytest.raises(AccountError) as error:
        cli_accounts.choose("claude-code", None, chat)
    assert _reason(error) == "chat_unreadable"

    cli_accounts.copy_choices(chat, tmp_path / "fork")
    with pytest.raises(AccountError):
        cli_accounts.choose("claude-code", None, tmp_path / "fork")
    cli_accounts.remember("claude-code", FIRST, chat)
    assert cli_accounts.choose("claude-code", None, chat).id == FIRST
    assert cli_accounts.choose("codex-cli", None, chat).id == work


@pytest.mark.parametrize("link", ["cli-accounts", "cli-accounts/codex-cli"])
def test_a_linked_folder_is_refused_and_keeps_its_mode(calls: Path, tmp_path: Path, link: str) -> None:
    """A symlink above the account folders gets no account and no change of mode at its target."""
    target = tmp_path / "elsewhere"
    target.mkdir()
    target.chmod(0o755)
    path = tmp_path / "state" / link
    path.parent.mkdir(parents=True)
    path.symlink_to(target)
    with pytest.raises(AccountError):
        cli_accounts.add("codex-cli")
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert list(target.iterdir()) == []


def test_a_linked_root_names_no_account_folder(calls: Path, tmp_path: Path) -> None:
    """An account folder below a linked root is refused."""
    work = cli_accounts.add("codex-cli").id
    root = tmp_path / "state" / "cli-accounts"
    root.rename(tmp_path / "elsewhere")
    root.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(AccountError) as error:
        cli_accounts.folder("codex-cli", work)
    assert _reason(error) == "removed"


def test_an_add_that_is_not_saved_leaves_no_folder(
    calls: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new folder goes away when the list cannot be written."""

    def full(_saved: object) -> None:
        """Fail like a full disk.

        Args:
            _saved: The accounts.
        """
        raise OSError("full")

    monkeypatch.setattr(cli_accounts, "_write", full)
    with pytest.raises(OSError, match="full"):
        cli_accounts.add("codex-cli")
    assert list((tmp_path / "state" / "cli-accounts" / "codex-cli").iterdir()) == []


def test_a_change_of_an_account_that_just_went_away_is_refused(calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A removal between the click and the save gives an error, not a saved change of nothing."""
    monkeypatch.setattr(cli_accounts, "find", lambda provider, account: cli_accounts.CliAccount(account, provider, "x"))
    with pytest.raises(AccountError) as error:
        cli_accounts.update("codex-cli", "0" * 32, default=True)
    assert _reason(error) == "removed"
    assert [row.default for row in cli_accounts.accounts("codex-cli")] == [True]


def test_default_and_pause(calls: Path) -> None:
    """The default cannot pause, and a paused account resumes on top of the order as the default."""
    work = cli_accounts.add("codex-cli").id
    with pytest.raises(AccountError) as error:
        cli_accounts.update("codex-cli", FIRST, paused=True)
    assert _reason(error) == "is_default"
    cli_accounts.update("codex-cli", work, paused=True)
    assert [(row.id, row.default, row.paused) for row in cli_accounts.accounts("codex-cli")] == [
        (FIRST, True, False),
        (work, False, True),
    ]
    rows = cli_accounts.update("codex-cli", work, default=True)
    assert [(row.id, row.default, row.paused) for row in rows] == [(work, True, False), (FIRST, False, False)]


def test_a_chat_keeps_its_account_when_the_default_changes(calls: Path, tmp_path: Path) -> None:
    """The pick wins, then the chat's own account, then the default."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    assert cli_accounts.choose("codex-cli", None, chat).id == FIRST
    cli_accounts.remember("codex-cli", FIRST, chat)
    cli_accounts.update("codex-cli", work, default=True)
    assert cli_accounts.choose("codex-cli", None, chat).id == FIRST
    assert cli_accounts.choose("codex-cli", work, chat).id == work
    assert cli_accounts.choose("codex-cli", None, tmp_path / "new").id == work
    assert cli_accounts.choose("claude-code", None, chat).id == FIRST


def test_a_chat_from_before_the_accounts_stays_on_the_first(calls: Path, tmp_path: Path) -> None:
    """A stored session of the same CLI belongs to the first account; another CLI's session says nothing."""
    cli_accounts.update("codex-cli", cli_accounts.add("codex-cli").id, default=True)
    (tmp_path / "cli-session.json").write_text('{"provider": "codex-cli", "resume_id": "s"}')
    assert cli_accounts.choose("codex-cli", None, tmp_path).id == FIRST
    (tmp_path / "cli-session.json").write_text('{"provider": "claude-code", "resume_id": "s"}')
    assert cli_accounts.choose("codex-cli", None, tmp_path).id != FIRST


def test_a_paused_account_takes_no_new_chat_and_no_subagent(calls: Path, tmp_path: Path) -> None:
    """A chat that already uses the account continues; a new chat and a subagent do not start on it."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    cli_accounts.keep_email("codex-cli", work, "work@example.com")
    cli_accounts.remember("codex-cli", work, chat)
    cli_accounts.update("codex-cli", work, paused=True)
    assert cli_accounts.choose("codex-cli", None, chat).id == work
    for refused in (
        lambda: cli_accounts.choose("codex-cli", work, tmp_path / "new"),
        lambda: cli_accounts.choose("codex-cli", None, chat, subagent=True),
    ):
        with pytest.raises(AccountError) as error:
            refused()
        assert (_reason(error), error.value.name) == ("paused", "work@example.com")


async def test_a_removed_account_never_becomes_another_one(calls: Path, tmp_path: Path) -> None:
    """A chat on a removed account fails, and its terminal gets no other account."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    cli_accounts.remember("codex-cli", work, chat)
    assert list(cli_accounts.chat_env(chat)) == ["CODEX_HOME"]
    await cli_accounts.remove("codex-cli", work)
    with pytest.raises(AccountError) as error:
        cli_accounts.choose("codex-cli", None, chat)
    assert _reason(error) == "removed"
    with pytest.raises(AccountError) as error:
        cli_accounts.chat_env(chat)
    assert _reason(error) == "removed"


@_BOTH
async def test_remove_signs_out_and_moves_only_its_own_folder(calls: Path, tmp_path: Path, provider: str) -> None:
    """Remove runs the vendor's sign-out on the account's folder, then puts that folder in the Trash."""
    work, other = (cli_accounts.add(provider).id for _ in range(2))
    folder = cli_accounts.folder(provider, work)
    for account in (work, other):
        (cli_accounts.folder(provider, account) / "signed-in").touch()
    assert [row.id for row in await cli_accounts.remove(provider, work)] == [FIRST, other]
    assert not folder.exists()
    assert (tmp_path / "trash" / work).is_dir()
    vendor = cli_accounts.VENDORS[provider]
    assert _calls(calls) == [
        f"{folder}|{' '.join(vendor.logout)}|none",
        f"{folder}|{' '.join(vendor.status)}|none",
    ]
    assert cli_accounts.signed_in(provider, other) is True
    assert (tmp_path / "home" / "first" / "signed-in").read_text() == "the first account"


@pytest.mark.parametrize("by_hand", [False, True])
async def test_remove_stops_the_kept_clis_of_the_account(
    calls: Path, monkeypatch: pytest.MonkeyPatch, by_hand: bool
) -> None:
    """A kept CLI and its background work do not outlive the account, also when its folder is gone already."""
    stopped: list[tuple[str, str]] = []

    async def stop(provider: str, account: str) -> None:
        """Record the account."""
        stopped.append((provider, account))

    monkeypatch.setattr(kept_clis, "stop_provider", stop)
    work = cli_accounts.add("claude-code").id
    folder = cli_accounts.folder("claude-code", work)
    if by_hand:
        folder.rmdir()
    assert [row.id for row in await cli_accounts.remove("claude-code", work)] == [FIRST]
    assert stopped == [("claude-code", str(folder))]


async def test_remove_keeps_the_folder_when_the_sign_out_fails(calls: Path, tmp_path: Path) -> None:
    """The login would outlive its folder, so the account stays until the CLI says it is signed out."""
    work = cli_accounts.add("claude-code").id
    folder = cli_accounts.folder("claude-code", work)
    for marker in ("signed-in", "stuck"):
        (folder / marker).touch()
    with pytest.raises(AccountError) as error:
        await cli_accounts.remove("claude-code", work)
    assert _reason(error) == "logout_failed"
    assert folder.is_dir()
    assert cli_accounts.find("claude-code", work).id == work


async def test_remove_refuses_the_first_and_a_used_account(calls: Path) -> None:
    """Neither of these removals runs a command."""
    work = cli_accounts.add("codex-cli").id
    with pytest.raises(AccountError) as error:
        await cli_accounts.remove("codex-cli", FIRST)
    assert _reason(error) == "first_account"
    with cli_accounts.using("codex-cli", work), pytest.raises(AccountError) as error:
        await cli_accounts.remove("codex-cli", work)
    assert _reason(error) == "in_use"
    assert _calls(calls) == []


async def test_a_removed_top_account_leaves_the_next_one_as_the_default(calls: Path) -> None:
    """The account below takes the new chats."""
    work = cli_accounts.add("codex-cli").id
    cli_accounts.reorder("codex-cli", [work, FIRST])
    assert [(row.id, row.default) for row in await cli_accounts.remove("codex-cli", work)] == [(FIRST, True)]


def _default(provider: str = "codex-cli") -> str:
    """Read which account new chats use.

    Args:
        provider: The provider.

    Returns:
        The account id.
    """
    [row] = [row for row in cli_accounts.accounts(provider) if row.default]
    return row.id


def test_the_users_order_is_saved_and_its_top_is_the_default(calls: Path) -> None:
    """The order stays after a new account, which goes last."""
    work, home = (cli_accounts.add("codex-cli").id for _ in range(2))
    rows = cli_accounts.reorder("codex-cli", [home, FIRST, work])
    assert [row.id for row in rows] == [home, FIRST, work]
    assert _default() == home
    new = cli_accounts.add("codex-cli").id
    assert [row.id for row in cli_accounts.accounts("codex-cli")] == [home, FIRST, work, new]
    assert [row.id for row in cli_accounts.accounts("claude-code")] == [FIRST]


def test_an_order_of_other_accounts_changes_nothing(calls: Path) -> None:
    """A stale window can send an order that misses, repeats or invents an account."""
    work = cli_accounts.add("codex-cli").id
    for ids in ([work], [work, work], [work, FIRST, "0" * 32], []):
        with pytest.raises(AccountError) as error:
            cli_accounts.reorder("codex-cli", ids)
        assert _reason(error) == "removed"
    assert [row.id for row in cli_accounts.accounts("codex-cli")] == [FIRST, work]


def test_the_next_account_takes_over_until_the_limit_resets(calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The order stays; the default moves down at each limit and back up at the reset."""
    now = 1_000_000.0
    monkeypatch.setattr(cli_accounts.time, "time", lambda: now)
    work, home = (cli_accounts.add("codex-cli").id for _ in range(2))
    cli_accounts.mark_limited("codex-cli", FIRST, now + 500)
    assert _default() == work
    cli_accounts.mark_limited("codex-cli", work, now + 900)
    assert _default() == home
    # With every account at its limit, the top one stays the default.
    cli_accounts.mark_limited("codex-cli", home, now + 900)
    assert _default() == FIRST
    assert [row.limited for row in cli_accounts.accounts("codex-cli")] == [True, True, True]
    now += 600
    assert [(row.id, row.limited) for row in cli_accounts.accounts("codex-cli")] == [
        (FIRST, False),
        (work, True),
        (home, True),
    ]
    assert _default() == FIRST


def test_an_account_with_a_known_sign_in_takes_over_first(calls: Path) -> None:
    """An account that never signed in is not picked for the user while another one can work."""
    _, home = (cli_accounts.add("codex-cli").id for _ in range(2))
    cli_accounts.keep_email("codex-cli", home, "home@example.com")
    assert _default() == FIRST
    cli_accounts.mark_limited("codex-cli", FIRST, None)
    assert _default() == home


@pytest.mark.parametrize(("resets_in", "lasts"), [(None, 3600), (-50, 60), (7200, 7200)])
def test_a_limit_without_a_usable_reset_time_still_ends(
    calls: Path, monkeypatch: pytest.MonkeyPatch, resets_in: float | None, lasts: float
) -> None:
    """Codex gives no reset time, and a past time would offer the account again at once.

    Args:
        calls: The file with the calls of the fake CLI.
        monkeypatch: The patcher.
        resets_in: The seconds until the reported reset, or ``None``.
        lasts: The seconds that the account stays limited.
    """
    now = 1_000_000.0
    monkeypatch.setattr(cli_accounts.time, "time", lambda: now)
    cli_accounts.add("codex-cli")
    cli_accounts.mark_limited("codex-cli", FIRST, None if resets_in is None else now + resets_in)
    now += lasts - 1
    assert cli_accounts.find("codex-cli", FIRST).limited
    now += 1
    assert not cli_accounts.find("codex-cli", FIRST).limited


def test_only_a_new_top_account_works_again_at_once(calls: Path) -> None:
    """A drag to the top is the user's choice; a drag of the others does not end their limit or pause."""
    work, home = (cli_accounts.add("codex-cli").id for _ in range(2))
    cli_accounts.mark_limited("codex-cli", FIRST, None)
    cli_accounts.mark_limited("codex-cli", work, None)
    cli_accounts.update("codex-cli", work, paused=True)
    kept = cli_accounts.reorder("codex-cli", [FIRST, home, work])
    assert [(row.id, row.limited, row.paused) for row in kept] == [
        (FIRST, True, False),
        (home, False, False),
        (work, True, True),
    ]
    moved = cli_accounts.reorder("codex-cli", [work, FIRST, home])
    assert [(row.id, row.limited, row.paused) for row in moved] == [
        (work, False, False),
        (FIRST, True, False),
        (home, False, False),
    ]
    assert _default() == work


@pytest.mark.parametrize("broken", [False, True], ids=["to_a_folder", "to_nothing"])
async def test_remove_refuses_a_folder_that_is_a_symlink(calls: Path, tmp_path: Path, broken: bool) -> None:
    """A link in place of the folder is never followed, signed out or moved."""
    work = cli_accounts.add("codex-cli").id
    folder = cli_accounts.folder("codex-cli", work)
    folder.rmdir()
    target = tmp_path / ("missing" if broken else "home")
    folder.symlink_to(target)
    with pytest.raises(AccountError) as error:
        await cli_accounts.remove("codex-cli", work)
    assert _reason(error) == "removed"
    assert folder.is_symlink()
    assert (tmp_path / "home" / "first" / "signed-in").exists()
    assert _calls(calls) == []


def test_an_id_from_elsewhere_names_no_folder(calls: Path) -> None:
    """An id that Skynet did not make is never part of a path."""
    with pytest.raises(AccountError):
        cli_accounts.folder_env("codex-cli", "../../home")


async def test_a_sign_out_ends_only_that_accounts_kept_clis(calls: Path) -> None:
    """The sign-out count of the other accounts does not change, so their warm CLIs stay."""
    work = cli_accounts.add("claude-code").id
    other = cli_accounts.add("claude-code").id
    folders = [str(cli_accounts.folder("claude-code", account)) for account in (work, other)]
    before = [kept_clis.login_count("claude-code", folder) for folder in ("", *folders)]
    await cli_accounts.sign_out("claude-code", work)
    after = [kept_clis.login_count("claude-code", folder) for folder in ("", *folders)]
    assert [new - old for new, old in zip(after, before, strict=True)] == [0, 1, 0]


@_BOTH
def test_the_exit_code_of_the_status_tells_the_sign_in(
    calls: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """0 is signed in, 1 is signed out, and any other end is no answer; Skynet's token stays out."""
    monkeypatch.setattr(cli_accounts, "claude_login_token", lambda _settings: "skynet-token")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "inherited-token")
    work = cli_accounts.add(provider).id
    folder = cli_accounts.folder(provider, work)
    assert cli_accounts.signed_in(provider, work) is False
    (folder / "signed-in").touch()
    assert cli_accounts.signed_in(provider, work) is True
    (folder / "broken").touch()
    assert cli_accounts.signed_in(provider, work) is None
    assert "token" not in calls.read_text()


@pytest.mark.parametrize("on_windows", [False, True])
def test_claudes_status_updates_the_email(calls: Path, monkeypatch: pytest.MonkeyPatch, on_windows: bool) -> None:
    """The email comes from the CLI's output on each system, stays without an answer, and goes at a sign-out.

    Args:
        calls: The folder of the fake CLI.
        monkeypatch: The patcher.
        on_windows: Whether the system is Windows.
    """
    monkeypatch.setattr(cli_accounts, "IS_WINDOWS", on_windows)
    work = cli_accounts.add("claude-code").id
    folder = cli_accounts.folder("claude-code", work)

    def shown() -> str:
        """Ask the CLI.

        Returns:
            The email that is then saved.
        """
        cli_accounts.own_sign_in("claude-code", work)
        return cli_accounts.find("claude-code", work).email

    (folder / "signed-in").write_text('{"loggedIn": true, "email": "work@example.com"}')
    assert shown() == "work@example.com"
    (folder / "broken").touch()
    assert shown() == "work@example.com"
    (folder / "broken").unlink()
    (folder / "signed-in").unlink()
    assert shown() == ""
    # An API key has no email, and an older CLI prints plain text.
    for printed in ('{"loggedIn": true}', "Logged in", "[]"):
        cli_accounts.keep_email("claude-code", work, "work@example.com")
        (folder / "signed-in").write_text(printed)
        assert shown() == ""


def _status_answers(
    monkeypatch: pytest.MonkeyPatch, account: str, answers: list[tuple[int, str]], *, change: bool = True
) -> list[int]:
    """Give each status command its own answer, and change the sign-in during the first one.

    Args:
        monkeypatch: The patcher.
        account: The Claude Code account.
        answers: The exit code and the email of each command.
        change: Whether the sign-in changes during the first command.

    Returns:
        A list that gets one item for each command.
    """
    asked: list[int] = []

    def status(*_args: Any) -> subprocess.CompletedProcess[str]:
        """Answer the next status command.

        Args:
            _args: Unused.

        Returns:
            The ended command.
        """
        code, email = answers[len(asked)]
        asked.append(code)
        if change and len(asked) == 1:
            cli_accounts.login_changed("claude-code", account)
        return subprocess.CompletedProcess([], code, json.dumps({"email": email}))

    monkeypatch.setattr(cli_accounts, "_command", status)
    return asked


@pytest.mark.parametrize(
    ("before", "after", "email"),
    [
        ((0, "old@example.com"), (1, ""), ""),
        ((0, "old@example.com"), (0, "new@example.com"), "new@example.com"),
        ((1, ""), (0, "new@example.com"), "new@example.com"),
    ],
)
def test_a_sign_in_that_changes_during_the_check_is_asked_again(
    calls: Path, monkeypatch: pytest.MonkeyPatch, before: tuple[int, str], after: tuple[int, str], email: str
) -> None:
    """A sign-out or a new sign-in during the check leaves the answer and the email of the present sign-in.

    Args:
        calls: The folder of the fake CLI.
        monkeypatch: The patcher.
        before: The exit code and the email of the first answer.
        after: The exit code and the email of the second answer.
        email: The email that stays saved.
    """
    account = cli_accounts.add("claude-code").id
    asked = _status_answers(monkeypatch, account, [before, after])
    assert cli_accounts.signed_in("claude-code", account) is (after[0] == 0)
    assert len(asked) == 2
    assert cli_accounts.find("claude-code", account).email == email


def test_a_check_during_a_sign_out_starts_no_second_cli(calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account is leaving, so the old answer saves no email and no new CLI uses the login."""
    account = cli_accounts.add("claude-code").id
    asked = _status_answers(monkeypatch, account, [(0, "old@example.com")])
    monkeypatch.setattr(cli_accounts, "is_leaving", lambda *_args: True)
    cli_accounts.signed_in("claude-code", account)
    assert len(asked) == 1
    assert cli_accounts.find("claude-code", account).email == ""


def test_an_email_from_before_a_change_is_not_saved(calls: Path) -> None:
    """Neither an old email nor an old empty answer replaces the email of the new sign-in."""
    account = cli_accounts.add("claude-code").id
    before = cli_accounts.sign_in_generation("claude-code", account)
    cli_accounts.login_changed("claude-code", account)
    now = cli_accounts.sign_in_generation("claude-code", account)
    cli_accounts.keep_email("claude-code", account, "new@example.com", now)
    for old in ("old@example.com", ""):
        cli_accounts.keep_email("claude-code", account, old, before)
        assert cli_accounts.find("claude-code", account).email == "new@example.com"


def test_a_sign_in_made_in_skynet_during_the_check_forgets_the_macs_email(
    calls: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first Claude account then uses Skynet's own sign-in, so the email of the Mac's one does not stay."""
    _status_answers(monkeypatch, cli_accounts.FIRST, [(0, "mac@example.com")], change=False)
    tokens = iter([None, "skynet-token"])
    monkeypatch.setattr(cli_accounts, "claude_login_token", lambda _settings: next(tokens))
    assert cli_accounts.signed_in("claude-code", cli_accounts.FIRST) is True
    assert cli_accounts.find("claude-code", cli_accounts.FIRST).email == ""


def test_the_list_of_an_older_app_loads_whole_and_survives_a_change(calls: Path, tmp_path: Path) -> None:
    """Accounts with user-given names and no email keep their ids, names and states, and the old default is on top."""
    ids = [letter * 32 for letter in "abc"]
    listed = tmp_path / "state" / "cli-accounts" / "accounts.json"
    listed.parent.mkdir(parents=True)
    old = {
        "codex-cli": [
            {"id": FIRST, "name": "", "default": False, "paused": False},
            {"id": ids[0], "name": "Work", "default": True, "paused": False},
            {"id": ids[1], "name": "עבודה", "default": False, "paused": True},
        ],
        "claude-code": [{"id": ids[2], "name": "Home", "default": False, "paused": False}],
    }
    listed.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    def shown(provider: str) -> list[tuple[str, str, bool, bool]]:
        """Read the accounts.

        Args:
            provider: The provider.

        Returns:
            The id, label, default and pause of each account.
        """
        return [(row.id, row.label, row.default, row.paused) for row in cli_accounts.accounts(provider)]

    codex = [(ids[0], "Work", True, False), (FIRST, "", False, False), (ids[1], "עבודה", False, True)]
    claude = [(FIRST, "", True, False), (ids[2], "Home", False, False)]
    assert (shown("codex-cli"), shown("claude-code")) == (codex, claude)
    cli_accounts.keep_email("codex-cli", ids[0], "work@example.com")
    cli_accounts.update("codex-cli", ids[1], paused=False)
    codex[0] = (ids[0], "work@example.com", True, False)
    codex[2] = (ids[1], "עבודה", False, False)
    assert (shown("codex-cli"), shown("claude-code")) == (codex, claude)


def test_an_email_that_is_not_saved_stays_out_of_the_log(
    calls: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The log says that the save failed, and not for whom."""
    work = cli_accounts.add("codex-cli").id
    (tmp_path / "state" / "cli-accounts" / "accounts.json").write_text("{damaged")
    cli_accounts.keep_email("codex-cli", work, "work@example.com")
    assert "was not saved" in caplog.text
    assert "@" not in caplog.text


def test_skynets_own_sign_in_answers_only_for_the_first_claude_account(
    calls: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chats on it use that sign-in, so the signed-out CLI of this Mac is not asked."""
    monkeypatch.setattr(cli_accounts, "claude_login_token", lambda _settings: "skynet-token")
    (tmp_path / "home" / "first" / "signed-in").unlink()
    assert cli_accounts.signed_in("claude-code", FIRST) is True
    assert _calls(calls) == []
    assert cli_accounts.signed_in("codex-cli", FIRST) is False


@_BOTH
def test_a_cli_that_cannot_run_gives_no_answer(calls: Path, tmp_path: Path, provider: str) -> None:
    """A status command that does not start is not a sign-out."""
    work = cli_accounts.add(provider).id
    (tmp_path / "fake-cli").chmod(0o644)
    assert cli_accounts.signed_in(provider, work) is None


@_BOTH
async def test_sign_in_types_the_vendors_command_on_the_accounts_folder(
    calls: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """The sign-in terminal runs the vendor's login on the new folder, also when the shell sets another one."""
    vendor = cli_accounts.VENDORS[provider]
    monkeypatch.setattr(host_login, "find_cli", lambda _name: str(tmp_path / "fake-cli"))
    monkeypatch.setitem(registry.PROVIDERS, provider, object())
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "inherited-token")
    monkeypatch.setenv(vendor.folder_variable, str(tmp_path / "home" / "first"))
    work = cli_accounts.add(provider).id
    key = f"{provider}@{work}"
    try:
        await host_login.start(key)
        for _ in range(200):
            found = host_login.state(key)
            if found and found["status"] != "running":
                break
            await asyncio.sleep(0.05)
        assert found is not None
        assert found["status"] == "done"
    finally:
        host_login.cancel(key)
    folder = cli_accounts.folder(provider, work)
    assert _calls(calls) == [f"{folder}|{' '.join(vendor.login)}|none"]
    assert cli_accounts.signed_in(provider, work) is True


@pytest.mark.parametrize("inherited", [True, False])
@_BOTH
async def test_sign_in_of_the_first_account_uses_the_folder_of_its_chats(
    calls: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, inherited: bool
) -> None:
    """The first account signs in on the inherited folder, or on none when the app has none."""
    vendor = cli_accounts.VENDORS[provider]
    monkeypatch.setattr(host_login, "find_cli", lambda _name: str(tmp_path / "fake-cli"))
    monkeypatch.setitem(registry.PROVIDERS, provider, object())
    folder = tmp_path / "home" / "first"
    if inherited:
        folder = tmp_path / "inherited"
        folder.mkdir()
        monkeypatch.setenv(vendor.folder_variable, str(folder))
    key = f"{provider}@first"
    try:
        await host_login.start(key)
        for _ in range(200):
            found = host_login.state(key)
            if found and found["status"] != "running":
                break
            await asyncio.sleep(0.05)
        assert found is not None
        assert found["status"] == "done"
    finally:
        host_login.cancel(key)
    assert _calls(calls) == [f"{folder}|{' '.join(vendor.login)}|none"]


@pytest.mark.parametrize(
    ("key", "kind", "reason"),
    [
        ("codex-cli@" + "0" * 32, "login", "removed"),
        ("codex-cli@" + "0" * 32, "install", "removed"),
        ("muse@" + "0" * 32, "login", "unknown_provider"),
    ],
)
async def test_sign_in_refuses_an_account_that_is_not_there(
    calls: Path, monkeypatch: pytest.MonkeyPatch, key: str, kind: Literal["login", "install"], reason: str
) -> None:
    """No shell starts for an unknown account, an install or another CLI."""
    monkeypatch.setitem(registry.PROVIDERS, "codex-cli", object())
    monkeypatch.setitem(registry.PROVIDERS, "muse", object())
    with pytest.raises(host_login.LoginError) as error:
        await host_login.start(key, kind)
    assert error.value.reason == reason
    assert host_login.state(key) is None


def test_a_fork_gets_its_sources_accounts(calls: Path, tmp_path: Path) -> None:
    """A copied chat stays on the accounts of its source, also when the source is older than the accounts."""
    work = cli_accounts.add("codex-cli").id
    cli_accounts.remember("codex-cli", work, tmp_path / "source")
    (tmp_path / "source" / "cli-session.json").write_text('{"provider": "claude-code", "resume_id": "s"}')
    cli_accounts.copy_choices(tmp_path / "source", tmp_path / "fork")
    assert cli_accounts.recorded("codex-cli", tmp_path / "fork") == work
    assert cli_accounts.recorded("claude-code", tmp_path / "fork") == FIRST


def test_the_latest_message_sets_the_picks_of_scheduled_runs(calls: Path, tmp_path: Path) -> None:
    """The picks replace each other, stay apart from the chat's own account, and go to a fork."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    cli_accounts.keep_picks({}, chat)
    assert not chat.exists()
    assert cli_accounts.subagent_picks(chat) == {}

    cli_accounts.keep_picks({"codex-cli": work, "muse": "x"}, chat)
    assert cli_accounts.subagent_picks(chat) == {"codex-cli": work}
    assert cli_accounts.recorded("codex-cli", chat) is None
    cli_accounts.remember("codex-cli", FIRST, chat)
    assert cli_accounts.subagent_picks(chat) == {"codex-cli": work}
    cli_accounts.copy_choices(chat, tmp_path / "fork")
    assert cli_accounts.subagent_picks(tmp_path / "fork") == {"codex-cli": work}

    cli_accounts.keep_picks({"claude-code": ""}, chat)
    assert cli_accounts.subagent_picks(chat) == {"claude-code": "", "codex-cli": FIRST}
    cli_accounts.keep_picks({}, chat)
    assert cli_accounts.subagent_picks(chat) == {"codex-cli": FIRST}


@_CHAT_DAMAGE
def test_a_damaged_file_gives_scheduled_runs_no_account_until_a_pick(
    calls: Path, tmp_path: Path, name: str, text: str
) -> None:
    """A message without a pick changes nothing; a pick counts for its CLI only, and the file's text stays."""
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    chat.mkdir()
    (chat / name).write_text(text)
    cli_accounts.keep_picks({}, chat)
    assert cli_accounts.subagent_picks(chat) == dict.fromkeys(cli_accounts.VENDORS, "")

    cli_accounts.keep_picks({"codex-cli": work}, chat)
    assert cli_accounts.subagent_picks(chat) == {**dict.fromkeys(cli_accounts.VENDORS, ""), "codex-cli": work}
    assert text in [path.read_text() for path in chat.iterdir()]
    for provider in cli_accounts.VENDORS:
        with pytest.raises(AccountError):
            cli_accounts.choose(provider, None, chat)


@pytest.fixture
def windows(calls: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Simulate Windows with the fake CLI.

    Args:
        calls: The file with the calls of the fake CLI.
        monkeypatch: The patcher.

    Returns:
        That file.
    """
    monkeypatch.setattr(cli_accounts, "IS_WINDOWS", True)
    return calls


@_BOTH
async def test_windows_moves_a_removed_account_to_the_apps_trash(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """The folder leaves the list whole, goes to the app's own trash, and the Mac trash never runs."""
    monkeypatch.setattr(cli_accounts, "_TRASH_BINARY", str(tmp_path / "must-not-run"))
    account = cli_accounts.add(provider)
    folder = cli_accounts.folder(provider, account.id)
    (folder / "chat.jsonl").write_text("mine")
    assert [entry.id for entry in await cli_accounts.remove(provider, account.id)] == [FIRST]
    [kept] = (tmp_path / "state" / "trash").iterdir()
    assert (kept / "chat.jsonl").read_text() == "mine"
    assert kept.name.startswith(folder.name)
    assert not folder.exists()


async def test_windows_keeps_an_account_that_it_cannot_move(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder that a program holds stays whole and on the list."""

    def held(_self: Path, _target: Path) -> None:
        """Fail like Windows when a program holds a file."""
        raise PermissionError("in use")

    account = cli_accounts.add("codex-cli")
    folder = cli_accounts.folder("codex-cli", account.id)
    (folder / "chat.jsonl").write_text("mine")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", held)
        with pytest.raises(AccountError) as error:
            await cli_accounts.remove("codex-cli", account.id)
    assert _reason(error) == "trash_failed"
    assert (folder / "chat.jsonl").read_text() == "mine"
    assert [entry.id for entry in cli_accounts.accounts("codex-cli")] == [FIRST, account.id]


@_BOTH
def test_the_sign_in_command_sets_the_account_without_env(windows: Path, provider: str) -> None:
    """Python removes the old token and folder in any case, and sets the account's own folder."""
    account = cli_accounts.add(provider)
    variable = cli_accounts.VENDORS[provider].folder_variable
    base = {"PATH": "p", "Claude_Code_OAuth_Token": "old", variable.lower(): "elsewhere"}
    argv, env = cli_accounts.login_command(provider, account.id, "cli.exe", base)
    assert argv == ["cli.exe", *cli_accounts.VENDORS[provider].login]
    assert env == {"PATH": "p", variable: str(cli_accounts.folder(provider, account.id))}
    assert cli_accounts.login_command(provider, FIRST, "cli.exe", base)[1] == {"PATH": "p"}
    assert cli_accounts.login_command(provider, FIRST, "cli.exe", {}, ("in", "--x"))[0] == ["cli.exe", "in", "--x"]


def test_windows_types_no_sign_in_line(windows: Path) -> None:
    """The line needs ``/usr/bin/env``; without it the sign-in could go to another account."""
    account = cli_accounts.add("claude-code")
    with pytest.raises(AccountError) as error:
        cli_accounts.login_line("claude-code", account.id, "claude.exe")
    assert _reason(error) == "not_available"


class _FakeProcess:
    """Stand in for an account command that ends well."""

    returncode = 0

    def __init__(self, _argv: list[str], **options: Any) -> None:
        """Record the start.

        Args:
            _argv: Unused.
            **options: The options of ``Popen``.
        """
        self.options = options

    def communicate(self, timeout: float) -> tuple[None, None]:
        """End at once.

        Args:
            timeout: Unused.

        Returns:
            No output.
        """
        return None, None


def test_windows_starts_an_account_command_with_the_system_variables_and_no_window(
    windows: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows program needs the variables to start; a key of the app stays out, and no console opens."""
    started: list[_FakeProcess] = []

    def popen(argv: list[str], **options: Any) -> _FakeProcess:
        """Start the fake.

        Args:
            argv: The command.
            **options: The options of ``Popen``.

        Returns:
            The fake process.
        """
        started.append(_FakeProcess(argv, **options))
        return started[-1]

    account = cli_accounts.add("codex-cli")
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(cli_accounts, "new_group_kwargs", lambda: {"creationflags": 7})
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("APP_SECRET_KEY", "not-for-the-cli")
    assert cli_accounts.own_sign_in("codex-cli", account.id) is True
    [process] = started
    env = process.options["env"]
    assert {name.upper(): value for name, value in env.items()}["SYSTEMROOT"] == r"C:\Windows"
    assert env["CODEX_HOME"] == str(cli_accounts.folder("codex-cli", account.id))
    assert "APP_SECRET_KEY" not in env
    assert process.options["creationflags"] == 7


# Writes to a file until it is stopped, as a CLI that hangs behind its ``.cmd`` file.
_BEATS = """import sys, time
for _ in range(600):
    with open(sys.argv[1], "a") as file:
        file.write("x")
    time.sleep(0.1)
"""


def _slow_command_ends_whole(shim: Path, beats: Path, monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Check that a command over its time limit ends together with the program that it started.

    Args:
        shim: The command, which starts the program that writes to ``beats``.
        beats: The file.
        monkeypatch: The patcher.
        seconds: The time limit.
    """
    account = cli_accounts.add("codex-cli")
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: str(shim))
    start = time.monotonic()
    assert cli_accounts._command("codex-cli", account.id, ("logout",), seconds) is None
    assert time.monotonic() - start < 30
    size = beats.stat().st_size
    assert size > 0
    time.sleep(1)
    assert beats.stat().st_size == size


def test_windows_ends_a_slow_account_command_with_its_child(
    windows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI behind the direct child cannot write in the account folder after the time limit."""
    script, beats, shim = tmp_path / "slow.py", tmp_path / "beats", tmp_path / "shim"
    script.write_text(_BEATS, encoding="utf-8")
    shim.write_text(f'#!/bin/sh\n"{sys.executable}" "{script}" "{beats}"\nexit 0\n', encoding="utf-8")
    shim.chmod(0o755)
    _slow_command_ends_whole(shim, beats, monkeypatch, 2)


def test_a_junction_names_no_account_folder(calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows says that a junction is a folder, so the check must ask for a link too."""
    account = cli_accounts.add("codex-cli")
    folder = cli_accounts.folder("codex-cli", account.id)
    monkeypatch.setattr(cli_accounts, "is_link", lambda path: Path(path) == folder)
    with pytest.raises(AccountError) as error:
        cli_accounts.folder("codex-cli", account.id)
    assert _reason(error) == "removed"
    with pytest.raises(AccountError) as error:
        cli_accounts._private_dir(folder)
    assert _reason(error) == "unreadable"


_real_windows = pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")


@pytest.mark.windows
@_real_windows
def test_real_trash_moves_a_folder_whole_or_not_at_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """While a program holds a file nothing moves; after that the whole folder moves."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    folder = tmp_path / "account"
    folder.mkdir()
    for name in ("a", "b"):
        (folder / name).write_text(name)
    with (folder / "b").open(), pytest.raises(AccountError) as error:
        cli_accounts._to_trash(folder)
    assert _reason(error) == "trash_failed"
    assert sorted(path.name for path in folder.iterdir()) == ["a", "b"]
    cli_accounts._to_trash(folder)
    [kept] = (tmp_path / "state" / "trash").iterdir()
    assert sorted(path.name for path in kept.iterdir()) == ["a", "b"]
    assert not folder.exists()


@pytest.mark.windows
@_real_windows
def test_real_junction_is_refused(tmp_path: Path) -> None:
    """A junction to another folder is not a private folder."""
    target, link = tmp_path / "target", tmp_path / "link"
    target.mkdir()
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    with pytest.raises(AccountError) as error:
        cli_accounts._private_dir(link)
    assert _reason(error) == "unreadable"


@pytest.mark.windows
@_real_windows
def test_real_account_command_starts_on_its_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real program starts with the small environment, can use the network library and sees the folder."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: sys.executable)
    monkeypatch.setattr(cli_accounts, "search_path", lambda: os.environ["PATH"])
    account = cli_accounts.add("codex-cli")
    folder = cli_accounts.folder("codex-cli", account.id)
    code = f"import os, socket, sys; socket.socket().close(); sys.exit(os.environ['CODEX_HOME'] != {str(folder)!r})"
    ended = cli_accounts._command("codex-cli", account.id, ("-c", code), 60)
    assert ended is not None
    assert ended.returncode == 0


@pytest.mark.windows
@_real_windows
def test_real_slow_cmd_file_ends_with_its_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An npm install gives a ``.cmd`` file, so ``cmd.exe`` is the direct child and the CLI is behind it."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_accounts, "search_path", lambda: os.environ["PATH"])
    script, beats, shim = tmp_path / "slow.py", tmp_path / "beats", tmp_path / "codex.cmd"
    script.write_text(_BEATS, encoding="utf-8")
    shim.write_text(f'@echo off\n"{sys.executable}" "{script}" "{beats}"\n', encoding="utf-8")
    _slow_command_ends_whole(shim, beats, monkeypatch, 4)
