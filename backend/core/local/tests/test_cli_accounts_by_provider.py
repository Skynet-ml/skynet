"""Tests for the accounts of Pi, OpenCode and fx, which keep one sign-in for each model provider.

The fake CLIs keep a sign-in as a marker file, and answer as Pi 1.11, OpenCode 2 and fx 0.0.18 do.
"""

from __future__ import annotations

import asyncio
import json
import stat
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.config import settings
from core.local import cli_accounts, cli_settings, cli_turn_runner, host_login, run_clis
from core.local.chat_providers import fx, kept_clis, opencode, pi, registry
from core.local.cli_accounts import FIRST, AccountError

# ``old`` in the home folder makes each CLI a version without the status command.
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
usual="$folder/opencode/opencode.db"
[ "${OPENCODE_DB:-$usual}" = "$usual" ] || folder=$(dirname "$OPENCODE_DB")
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
    # ``openai`` and ``anthropic`` stand for the sign-ins of the ``codex`` and the ``vercel`` provider.
    "fx": """#!/bin/sh
folder="${FX_HOME:-$HOME/first}"
[ "$folder" = "$HOME/first" ] || [ "$FX_DISABLE_KEYCHAIN" = 1 ] || folder="$HOME/keychain"
"""
    + _LOG
    + """mkdir -p "$folder/kept"
case "$1" in
  login) touch "$folder/kept/anthropic" ;;
  logout)
    case "$2" in codex) name=openai ;; vercel) name=anthropic ;; *) name="$2" ;; esac
    [ -f "$folder/stuck" ] || rm -f "$folder/kept/$name" ;;
  status)
    case "$FX_PROVIDER" in
      codex) name=openai auth="Codex subscription" ;;
      gateway) name=anthropic auth="fx login" ;;
      google) name=google auth="Google AI Ultra plan" ;;
      grok) name=grok auth="Grok subscription" ;;
    esac
    [ -f "$folder/kept/$name" ] || auth=missing
    [ "$name$auth" = anthropicmissing ] && [ -f "$folder/kept/api-key" ] && auth="stored API key (profile file)"
    echo "{\\"auth\\": \\"$auth\\"}" ;;
esac
""",
}
_EACH = pytest.mark.parametrize("provider", ["pi", "opencode", "fx"])


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake CLIs and an empty state folder.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The home folder. Its ``calls.log`` has one line for each call of a fake CLI.
    """
    found = tmp_path / "home"
    found.mkdir()
    (found / "calls.log").touch()
    for name, text in _FAKES.items():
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


@_EACH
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


@_EACH
async def test_the_first_account_signs_in_on_the_usual_folder(home: Path, provider: str) -> None:
    """The first account gets no folder from Skynet, and it can work with no stored sign-in."""
    assert cli_accounts.folder_env(provider, FIRST) == {}
    assert cli_accounts.signed_in(provider, FIRST) is None
    assert await _sign_in(f"{provider}@first") == "done"
    assert _kept(home / "first") == ["anthropic"]
    assert cli_accounts.signed_in(provider, FIRST) is True


@_EACH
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


@_EACH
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
        ("fx", 0, '{"auth": "missing"}', []),
        ("fx", 0, '{"auth": "Codex subscription", "auth_expired": true}', [()]),
        ("fx", 0, '{"auth": "stored API key (profile file)"}', [()]),
        ("fx", 0, '{"auth": "AI_GATEWAY_API_KEY"}', None),
        ("fx", 0, '{"auth": "Gemini API key"}', None),
        ("fx", 0, '{"auth": ["missing"]}', None),
        ("fx", 0, "{}", None),
        ("fx", 0, "Sign in first", None),
        ("fx", 1, '{"auth": "missing"}', None),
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


async def test_an_added_fx_account_ends_each_of_its_sign_ins(home: Path) -> None:
    """fx tells about one provider at a time and ends one login at a time, so Skynet asks and ends all four."""
    work = cli_accounts.add("fx").id
    folder = cli_accounts.folder("fx", work)
    assert cli_accounts.folder_env("fx", work) == {"FX_HOME": str(folder), "FX_DISABLE_KEYCHAIN": "1"}
    for name in ("anthropic", "google", "openai", "grok"):
        _keep(folder, name)
        assert cli_accounts.signed_in("fx", work) is True
        (folder / "kept" / name).unlink()
    _keep(folder, "anthropic", "google", "openai", "grok")
    await cli_accounts.sign_out("fx", work)
    assert _kept(folder) == []


async def test_a_saved_gateway_key_that_fx_cannot_remove_is_no_sign_out(home: Path) -> None:
    """``fx logout vercel`` ends the login and leaves a saved AI Gateway key, with which the account still works."""
    work = cli_accounts.add("fx").id
    folder = cli_accounts.folder("fx", work)
    _keep(folder, "anthropic", "api-key")
    with pytest.raises(AccountError) as error:
        await cli_accounts.sign_out("fx", work)
    assert error.value.reason == "logout_failed"
    assert _kept(folder) == ["api-key"]


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (["missing"] * 4, False),
        (["missing", "Gemini API key", "missing", "missing"], None),
        (["AI_GATEWAY_API_KEY", "missing", "Codex subscription", "missing"], True),
        (["missing", None], None),
    ],
)
def test_an_fx_answer_that_does_not_tell_hides_no_sign_in(
    home: Path, monkeypatch: pytest.MonkeyPatch, answers: list[str | None], expected: bool | None
) -> None:
    """The account is signed out only when fx says so for each provider, and a CLI that hangs is asked no more.

    Args:
        home: The home folder.
        monkeypatch: The patcher.
        answers: What fx says for each provider; ``None`` for a command that took too long.
        expected: Whether the account is signed in.
    """
    work = cli_accounts.add("fx").id
    left = iter(answers)

    def status(*_args: object) -> subprocess.CompletedProcess[str] | None:
        """Give the next answer.

        Args:
            *_args: The arguments of ``_command``.

        Returns:
            The ended command, or ``None``.
        """
        auth = next(left)
        return None if auth is None else subprocess.CompletedProcess([], 0, json.dumps({"auth": auth}), "")

    monkeypatch.setattr(cli_accounts, "_command", status)
    assert cli_accounts.signed_in("fx", work) is expected


def test_a_shared_terminal_gets_no_opencode_folder(home: Path, tmp_path: Path) -> None:
    """OpenCode's folder variables would also move the data of every other program in the terminal."""
    picks = {provider: cli_accounts.add(provider).id for provider in ("pi", "opencode", "fx")}
    assert cli_accounts.chat_env(tmp_path / "chat", picks) == {
        **cli_accounts.folder_env("pi", picks["pi"]),
        **cli_accounts.folder_env("fx", picks["fx"]),
    }
    assert set(cli_accounts.folder_env("opencode", picks["opencode"])) == {
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "OPENCODE_DB",
    }


async def test_a_moved_opencode_database_stays_with_the_first_account(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's ``OPENCODE_DB`` holds the first sign-in, so an added account must not read, change or empty it."""
    shared = home / "shared"
    _keep(shared, "openai")
    monkeypatch.setattr(cli_settings, "user_env", lambda provider: {"OPENCODE_DB": str(shared / "mine.db")})
    work = cli_accounts.add("opencode").id
    folder = cli_accounts.folder("opencode", work)
    turn = opencode.opencode_env("password", cli_accounts.folder_env("opencode", work))
    assert Path(turn["OPENCODE_DB"]).is_relative_to(folder)
    assert [cli_accounts.signed_in("opencode", account) for account in (FIRST, work)] == [True, False]
    assert await _sign_in(f"opencode@{work}") == "done"
    assert [_kept(shared), _kept(folder)] == [["openai"], ["anthropic"]]
    await cli_accounts.sign_out("opencode", work)
    assert [_kept(shared), _kept(folder)] == [["openai"], []]


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Use the real providers, and note the account's folder of each CLI start in place of the start.

    Args:
        monkeypatch: The patcher.

    Returns:
        The folders, ``None`` for the first account.
    """
    folders: list[str | None] = []

    async def pi_start(self: pi.PiChatSession, args: list[str], cwd: Path, env: dict[str, str]) -> None:
        """Note Pi's folder.

        Args:
            self: The session.
            args: The arguments.
            cwd: The working folder.
            env: The environment.

        Raises:
            OSError: Always.
        """
        folders.append(env.get("PI_CODING_AGENT_DIR"))
        raise OSError

    async def opencode_start(self: opencode.OpenCodeSession, cwd: Path, extra_env: dict[str, str]) -> None:
        """Note OpenCode's folder.

        Args:
            self: The session.
            cwd: The working folder.
            extra_env: The account's variables.

        Raises:
            OSError: Always.
        """
        folders.append(extra_env.get("XDG_DATA_HOME"))
        raise OSError

    async def fx_probe(self: fx.FxChatSession, args: list[str], env: dict[str, str], cwd: str) -> dict[str, str]:
        """Note fx's folder.

        Args:
            self: The session.
            args: The arguments.
            env: The environment.
            cwd: The working folder.

        Returns:
            An answer with no sign-in.
        """
        folders.append(env.get("FX_HOME"))
        return {"auth": "missing"}

    monkeypatch.setattr(pi.PiChatSession, "_start", pi_start)
    monkeypatch.setattr(opencode.OpenCodeSession, "_start", opencode_start)
    monkeypatch.setattr(fx.FxChatSession, "_probe", fx_probe)
    monkeypatch.setattr(registry, "_refresh", AsyncMock())
    monkeypatch.setattr(registry, "PROVIDERS", {"pi": pi.PROVIDER, "opencode": opencode.PROVIDER, "fx": fx.PROVIDER})
    for provider in registry.PROVIDERS.values():
        monkeypatch.setattr(type(provider), "available", lambda self: True)
    return folders


@_EACH
async def test_the_model_list_follows_the_account(home: Path, asked: list[str | None], provider: str) -> None:
    """The menu lists what the sign-ins of the picked account give, or of the default with no pick."""
    work = cli_accounts.add(provider).id
    folder = str(cli_accounts.folder(provider, work))
    _keep(Path(folder), "openai")
    cli_accounts.reorder(provider, [work, FIRST])
    for account, expected in ((work, folder), (FIRST, None), (None, folder)):
        asked.clear()
        await registry.host_cli_listing(provider_id=provider, accounts={provider: account})
        assert set(asked) == {expected}


async def test_only_opencode_lists_its_models_in_the_projects_folder(
    home: Path, asked: list[str | None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OpenCode starts in the chat's folder, whose config can add models; a listing without one keeps its default.

    Args:
        home: The fake home.
        asked: The fake CLI starts.
        monkeypatch: The patcher.
        tmp_path: The project folder.
    """
    folders: list[Path] = []

    async def start(self: opencode.OpenCodeSession, cwd: Path, extra_env: dict[str, str]) -> None:
        """Note the working folder.

        Args:
            self: The session.
            cwd: The working folder.
            extra_env: The account's variables.

        Raises:
            OSError: Always.
        """
        folders.append(cwd)
        raise OSError

    monkeypatch.setattr(opencode.OpenCodeSession, "_start", start)
    await registry.host_cli_listing(project=tmp_path)
    await registry.host_cli_listing()
    assert folders[0] == tmp_path
    assert len(folders) == 2
    assert folders[1] != tmp_path


@pytest.mark.parametrize("provider", ["pi", "opencode"])
async def test_the_command_list_follows_the_account(home: Path, asked: list[str | None], provider: str) -> None:
    """The composer's menu shows the commands of the chat's account."""
    work = cli_accounts.add(provider).id
    for account in (work, FIRST):
        env = cli_accounts.folder_env(provider, account)
        with pytest.raises(OSError):
            if provider == "pi":
                await pi.PROVIDER.list_commands(env)
            else:
                await anext(opencode.PROVIDER.list_commands(env))
    assert asked == [str(cli_accounts.folder(provider, work)), None]


@_EACH
async def test_a_run_is_checked_on_the_account_that_it_uses(home: Path, asked: list[str | None], provider: str) -> None:
    """The run setup asks the default account, but the first one for OpenCode, as the run does."""
    work = cli_accounts.add(provider).id
    folder = str(cli_accounts.folder(provider, work))
    _keep(Path(folder), "openai")
    cli_accounts.reorder(provider, [work, FIRST])
    await run_clis.run_cli_list(provider)
    assert set(asked) == {None if provider == "opencode" else folder}


def test_a_run_uses_the_first_opencode_account(home: Path) -> None:
    """A run's private folder has the first account's sign-in, so the order of the accounts does not count."""
    for provider in ("pi", "opencode", "fx"):
        work = cli_accounts.add(provider).id
        _keep(cli_accounts.folder(provider, work), "openai")
        cli_accounts.reorder(provider, [work, FIRST])
        assert cli_accounts.choose(provider).id == work
        assert cli_turn_runner._account_id(provider) == (FIRST if provider == "opencode" else work)


@pytest.mark.parametrize("provider", ["copilot", "muse", "kiro"])
def test_a_cli_without_a_proven_second_sign_in_takes_no_second_account(home: Path, provider: str) -> None:
    """The comment above ``VENDORS`` has the reason for each one."""
    with pytest.raises(AccountError) as error:
        cli_accounts.add(provider)
    assert error.value.reason == "unknown_provider"


@pytest.mark.parametrize(
    "provider", ["claude-code", "codex-cli", "antigravity", "pi", "opencode", "fx", "acp:factory-droid"]
)
def test_a_chat_switches_accounts_until_the_user_turns_it_off(home: Path, provider: str) -> None:
    """The switch is on by default, and a removed value turns it on again."""
    [field] = [row for row in cli_settings.fields_for(provider) if row["key"] == "autoSwitchAccount"]
    assert (field["kind"], field["default"]) == ("toggle", True)
    assert cli_settings.switches_accounts(provider)
    for value, switches in ((False, False), (True, True), (False, False), (None, True)):
        cli_settings.save_settings(provider, {"values": {"autoSwitchAccount": value}})
        assert cli_settings.switches_accounts(provider) is switches


@pytest.mark.parametrize("provider", ["copilot", "muse", "unknown"])
def test_a_cli_with_one_account_has_no_switch(home: Path, provider: str) -> None:
    """There is no other account to go to, so the settings must not offer it."""
    assert "autoSwitchAccount" not in {row["key"] for row in cli_settings.fields_for(provider)}
    assert not cli_settings.switches_accounts(provider)
