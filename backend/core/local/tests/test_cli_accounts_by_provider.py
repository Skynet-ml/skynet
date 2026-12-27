"""Tests for the accounts of Pi and OpenCode, which keep one sign-in for each model provider.

The fake CLIs keep a sign-in as a marker file, and answer as Pi 1.11 and OpenCode 2 do.
"""

from __future__ import annotations

import asyncio
import stat
import subprocess
from pathlib import Path

import pytest

from core.config import settings
from core.local import cli_accounts, cli_turn_runner, host_login
from core.local.chat_providers import kept_clis, registry
from core.local.cli_accounts import FIRST, AccountError

# ``old`` in the home folder makes both CLIs a version without the status command.
_LOG = 'echo "$folder|$*|${CLAUDE_CODE_OAUTH_TOKEN:-none}" >> "$HOME/calls.log"\n[ -f "$HOME/old" ] && exit 1\n'
_FAKES = {
    "pi": """#!/bin/sh
folder="${PI_CODING_AGENT_DIR:-$HOME/first}"
"""
    + _LOG
    + """mkdir -p "$folder/kept"
if [ "$1" = auth ]; then
  if [ -f "$folder/kept/$3" ]; then [ -f "$folder/stuck" ] || rm "$folder/kept/$3"; exit 0; fi
  names=$(ls "$folder/kept" | paste -sd, - | sed 's/,/, /g')
  echo "Stored credentials: ${names:-none}" >&2
  exit 1
fi
read -r line
[ "$line" = "/login" ] && touch "$folder/kept/anthropic"
""",
    "opencode": """#!/bin/sh
folder="${XDG_DATA_HOME:-$HOME/first}"
[ "${XDG_STATE_HOME:-$folder/state}" = "$folder/state" ] || folder="wrong state folder"
"""
    + _LOG
    + """mkdir -p "$folder/kept"
case "$2" in
  login) touch "$folder/kept/anthropic" ;;
  logout) [ -f "$folder/stuck" ] || { [ "$5" = "id-$4" ] && rm "$folder/kept/$4"; } ;;
  list)
    printf '[{"id":"env","name":"Env","connections":[{"type":"env","name":"SOME_KEY"}]}'
    for name in $(ls "$folder/kept"); do
      printf ',{"id":"%s","name":"x","connections":[{"type":"credential","id":"id-%s"}]}' "$name" "$name"
    done
    echo ']' ;;
esac
""",
}
_BOTH = pytest.mark.parametrize("provider", ["pi", "opencode"])


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake CLIs, a fake Trash and an empty state folder.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The home folder. Its ``calls.log`` has one line for each call of a fake CLI.
    """
    found = tmp_path / "home"
    found.mkdir()
    (found / "calls.log").touch()
    (tmp_path / "trash").mkdir()
    for name, text in {**_FAKES, "fake-trash": f'#!/bin/sh\nmv "$1" "{tmp_path}/trash/"\n'}.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    for provider in _FAKES:
        for name in cli_accounts.VENDORS[provider].variables:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setitem(registry.PROVIDERS, provider, object())
    monkeypatch.setenv("HOME", str(found))
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    for module in (cli_accounts, host_login):
        monkeypatch.setattr(module, "find_cli", lambda name: str(tmp_path / name))
    monkeypatch.setattr(cli_accounts, "_TRASH_BINARY", str(tmp_path / "fake-trash"))
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())
    return found


def _keep(folder: Path, *names: str) -> None:
    """Store sign-ins in a folder.

    Args:
        folder: The account's folder.
        *names: The model providers.
    """
    (folder / "kept").mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / "kept" / name).touch()


def _kept(folder: Path) -> list[str]:
    """Return the model providers that a folder has a sign-in for.

    Args:
        folder: The account's folder.

    Returns:
        The names, sorted.
    """
    return sorted(path.name for path in (folder / "kept").glob("*"))


async def _sign_in(key: str) -> str:
    """Run a sign-in to its end.

    Args:
        key: ``<provider id>@<account id>``.

    Returns:
        The last status.
    """
    try:
        await host_login.start(key)
        for _ in range(200):
            found = host_login.state(key)
            if found and found["status"] != "running":
                return found["status"]
            await asyncio.sleep(0.05)
        return "running"
    finally:
        host_login.cancel(key)


@_BOTH
async def test_two_accounts_sign_in_and_out_in_their_own_folders(
    home: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """The vendor's own login and logout change only the folder of the account."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "inherited-token")
    _keep(home / "first", "openai")
    one, two = cli_accounts.add(provider).id, cli_accounts.add(provider).id
    folders = [cli_accounts.folder(provider, account) for account in (one, two)]
    assert [stat.S_IMODE(folder.stat().st_mode) for folder in folders] == [0o700, 0o700]
    assert [cli_accounts.signed_in(provider, account) for account in (FIRST, one, two)] == [True, False, False]
    assert await _sign_in(f"{provider}@{one}") == "done"
    assert (home / "calls.log").read_text().splitlines()[-1].endswith("|none")
    assert [_kept(folder) for folder in (home / "first", *folders)] == [["openai"], ["anthropic"], []]
    assert [cli_accounts.signed_in(provider, account) for account in (FIRST, one, two)] == [True, True, False]
    _keep(folders[0], "openai")
    _keep(folders[1], "openai")
    await cli_accounts.sign_out(provider, one)
    assert [_kept(folder) for folder in (home / "first", *folders)] == [["openai"], [], ["openai"]]


@_BOTH
async def test_the_first_account_signs_in_on_the_usual_folder(home: Path, provider: str) -> None:
    """The first account gets no folder from Skynet, and it can work with no stored sign-in."""
    assert cli_accounts.folder_env(provider, FIRST) == {}
    assert cli_accounts.signed_in(provider, FIRST) is None
    assert await _sign_in(f"{provider}@first") == "done"
    assert _kept(home / "first") == ["anthropic"]
    assert cli_accounts.signed_in(provider, FIRST) is True


@_BOTH
async def test_a_sign_out_that_leaves_a_sign_in_is_an_error(home: Path, provider: str) -> None:
    """The app does not say that the account is signed out while the CLI still keeps a sign-in."""
    work = cli_accounts.add(provider).id
    folder = cli_accounts.folder(provider, work)
    _keep(folder, "openai")
    (folder / "stuck").touch()
    with pytest.raises(AccountError) as error:
        await cli_accounts.sign_out(provider, work)
    assert error.value.reason == "logout_failed"
    assert _kept(folder) == ["openai"]


@_BOTH
async def test_an_older_cli_gives_no_answer(home: Path, provider: str) -> None:
    """Without the status command the state is not known, and a sign-out does not claim success."""
    work = cli_accounts.add(provider).id
    (home / "old").touch()
    assert cli_accounts.signed_in(provider, work) is None
    with pytest.raises(AccountError) as error:
        await cli_accounts.sign_out(provider, work)
    assert error.value.reason == "logout_failed"


@pytest.mark.parametrize(
    ("provider", "code", "output", "stored"),
    [
        ("pi", 1, "Stored credentials: none", []),
        ("pi", 1, "Unknown provider\nStored credentials: a, b-c", [("a",), ("b-c",)]),
        ("pi", 1, "Stored credentials: --all", None),
        ("pi", 0, "Stored credentials: a", None),
        ("pi", 1, "Unknown command: auth", None),
        ("opencode", 0, "[]", []),
        ("opencode", 0, '[{"id": "a", "connections": [{"type": "credential", "id": "1"}]}]', [("a", "1")]),
        ("opencode", 0, '[{"id": "a", "connections": [{"type": "credential", "id": "--all"}]}]', None),
        ("opencode", 0, '[{"id": "a"}]', None),
        ("opencode", 0, "┌  Credentials", None),
        ("opencode", 1, "[]", None),
    ],
)
def test_only_a_known_answer_names_the_stored_sign_ins(
    provider: str, code: int, output: str, stored: list[tuple[str, ...]] | None
) -> None:
    """An answer in another form does not tell, and an id can never be an option of the logout command.

    Args:
        provider: The provider.
        code: The exit code.
        output: What the CLI prints.
        stored: The arguments that end each sign-in.
    """
    read = cli_accounts.VENDORS[provider].stored
    assert read is not None
    assert read(subprocess.CompletedProcess([], code, output, output)) == stored


def test_a_shared_terminal_gets_no_opencode_folder(home: Path, tmp_path: Path) -> None:
    """OpenCode's folder variables would also move the data of every other program in the terminal."""
    picks = {provider: cli_accounts.add(provider).id for provider in ("pi", "opencode")}
    assert cli_accounts.chat_env(tmp_path / "chat", picks) == cli_accounts.folder_env("pi", picks["pi"])
    assert set(cli_accounts.folder_env("opencode", picks["opencode"])) == {"XDG_DATA_HOME", "XDG_STATE_HOME"}


def test_a_run_uses_the_first_opencode_account(home: Path) -> None:
    """A run's private folder has the first account's sign-in, so the order of the accounts does not count."""
    for provider in ("pi", "opencode"):
        work = cli_accounts.add(provider).id
        _keep(cli_accounts.folder(provider, work), "openai")
        cli_accounts.update(provider, work, default=True)
        assert cli_accounts.choose(provider).id == work
        assert cli_turn_runner._account_id(provider) == (work if provider == "pi" else FIRST)


@pytest.mark.parametrize("provider", ["copilot", "antigravity", "fx", "muse", "kiro"])
def test_a_cli_without_a_proven_second_sign_in_takes_no_second_account(home: Path, provider: str) -> None:
    """The comment above ``VENDORS`` has the reason for each one."""
    with pytest.raises(AccountError) as error:
        cli_accounts.add(provider)
    assert error.value.reason == "unknown_provider"
