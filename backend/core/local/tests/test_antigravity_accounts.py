"""Tests: each Antigravity account has its own profile, sign-in and login, and the first one stays as it was.

A fake ``agy`` logs its arguments and sign-in variables, so each test sees every start.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.exceptions import ServiceError
from core.local import cli_accounts, cli_quota, cli_settings, host_login
from core.local.chat_providers import antigravity, antigravity_sign_in, kept_clis, registry
from core.local.chat_providers.base import ChatMode, SignedOutModels
from core.service_gateway.agents.cli_turn import CliTurnSettings, run_host_cli_turn
from core.service_gateway.tests.test_cli_turn_accounts import _never, _program

_CLI = "antigravity"
_KEY = "made-up-key"
_AGY = """#!{python}
import json, os, pathlib, sys
names = ("GEMINI_HOME", "GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_CLI_FORCE_FILE_TOKEN_STORAGE")
with pathlib.Path({log!r}).open("a") as log:
    log.write(json.dumps({{"args": sys.argv[1:], "env": {{name: os.environ.get(name) for name in names}}}}) + "\\n")
options = [{{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": "pro",
             "options": [{{"value": "pro", "name": "Pro"}}]}}]
results = {{"initialize": {{"protocolVersion": 1, "agentCapabilities": {{}}, "authMethods": []}},
            "session/new": {{"sessionId": "s", "configOptions": options}},
            "session/prompt": {{"stopReason": "end_turn"}}}}
for line in sys.stdin:
    message = json.loads(line)
    if "id" in message:
        answer = {{"jsonrpc": "2.0", "id": message["id"], "result": results.get(message["method"], {{}})}}
        print(json.dumps(answer), flush=True)
"""


@pytest.fixture
def agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake ``agy`` with an empty state folder and a saved Gemini key on the first account.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The log with one JSON line for each start.
    """
    log = tmp_path / "starts.log"
    log.touch()
    binary = tmp_path / "agy"
    binary.write_text(_AGY.format(python=sys.executable, log=str(log)))
    binary.chmod(0o755)
    (tmp_path / "home").mkdir()
    for name in cli_accounts.VENDORS[_CLI].variables:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    for module in (cli_accounts, host_login):
        monkeypatch.setattr(module, "find_cli", lambda _name: str(binary))
    monkeypatch.setattr(registry, "PROVIDERS", {_CLI: antigravity.PROVIDER})
    monkeypatch.setattr(registry, "_account_rows", {})
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())
    monkeypatch.setattr(antigravity_sign_in, "SIGN_IN", antigravity_sign_in.SignIn())
    monkeypatch.setattr(antigravity_sign_in, "_added", {})
    first = antigravity_sign_in.Method("gemini-api-key", "", "", True)
    monkeypatch.setattr(antigravity_sign_in, "sign_in_method", lambda: first)
    monkeypatch.setattr(cli_settings, "secret_for", lambda _provider, _name: _KEY)
    return log


def _add(*, signed_in: bool = True) -> tuple[str, Path]:
    """Add an account.

    Args:
        signed_in: Whether it gets a made-up token file.

    Returns:
        Its id and its folder.
    """
    account = cli_accounts.add(_CLI).id
    folder = cli_accounts.folder(_CLI, account)
    if signed_in:
        _token(folder).parent.mkdir(parents=True, exist_ok=True)
        _token(folder).write_text("made up")
    return account, folder


def _token(folder: Path) -> Path:
    """Return the path of a profile's Google sign-in.

    Args:
        folder: The profile.

    Returns:
        The file.
    """
    return folder / antigravity_sign_in.DATA_FOLDER / "antigravity-oauth-token"


def _first_profile() -> Path:
    """Return the first account's profile, which must never move.

    Returns:
        The folder.
    """
    return Path(str(settings.local_state_dir)) / "chat-providers" / "antigravity"


def _starts(log: Path) -> list[dict[str, Any]]:
    """Read what each start of ``agy`` got.

    Args:
        log: The log.

    Returns:
        The arguments and the variables of each start.
    """
    return [json.loads(line) for line in log.read_text().splitlines()]


def _chat(folder: Path) -> Path:
    """Make a chat's folder.

    Args:
        folder: The folder.

    Returns:
        The folder.
    """
    folder.mkdir()
    return folder


async def _send(folder: Path, account: str, *, subagent: bool = False) -> str:
    """Send one message to a new chat.

    Args:
        folder: The chat's folder.
        account: The account that the user picked.
        subagent: Whether a subagent runs the turn.

    Returns:
        The reply.
    """
    return await run_host_cli_turn(
        _program(),
        model="antigravity/pro",
        cwd=folder,
        mode=ChatMode.SUPERVISED,
        system_prompt="Be brief.",
        history=[],
        fields={"wizard_state": "{}", "user_message": "hi"},
        state_file=folder / "cli-session.json",
        emit=[].append,
        approve=_never,
        turn_settings=CliTurnSettings(account=account, subagent=subagent),
        keep_alive=False,
    )


@pytest.mark.parametrize("subagent", [False, True])
async def test_a_turn_runs_in_its_accounts_profile_and_never_with_the_first_accounts_key(
    agy: Path, tmp_path: Path, subagent: bool
) -> None:
    """Each turn names its own profile; only the first account gets the saved key.

    Args:
        agy: The log of the starts.
        tmp_path: Holds the chats.
        subagent: Whether a subagent runs the turns.
    """
    (one, one_folder), (two, two_folder) = _add(), _add()
    profiles = {cli_accounts.FIRST: _first_profile(), one: one_folder, two: two_folder}
    for account in profiles:
        await _send(_chat(tmp_path / f"chat-{account}"), account, subagent=subagent)
    starts = _starts(agy)
    assert [start["args"][:-1] for start in starts] == [
        ["acp", "--gemini-dir", str(profile), "--app-data-dir", "antigravity-acp", "--log-file"]
        for profile in profiles.values()
    ]
    assert [start["env"]["GEMINI_HOME"] for start in starts] == [str(profile) for profile in profiles.values()]
    assert [start["env"]["GEMINI_API_KEY"] for start in starts] == [_KEY, None, None]
    assert [start["env"]["GOOGLE_API_KEY"] for start in starts] == [None, None, None]
    assert [start["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] for start in starts] == [None, "1", "1"]
    for folder in (one_folder, two_folder):
        written = json.loads((folder / antigravity_sign_in.DATA_FOLDER / "settings.json").read_text())
        assert written == {"auth": {"type": "oauth-personal"}}
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_the_first_account_sets_no_variable(agy: Path) -> None:
    """The first account keeps the folder that Skynet always used; an added one names its own.

    Args:
        agy: The log of the starts.
    """
    account, folder = _add()
    assert cli_accounts.folder_env(_CLI, cli_accounts.FIRST) == {}
    assert cli_accounts.folder_env(_CLI, account) == {
        "GEMINI_HOME": str(folder),
        "AGY_ACP_FORCE_FILE_STORAGE": "1",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
    }
    assert not _starts(agy)


def test_each_account_tells_its_own_sign_in_and_nothing_starts(agy: Path) -> None:
    """The token file of an account answers for that account only.

    Args:
        agy: The log of the starts.
    """
    (one, _), (two, two_folder) = _add(), _add(signed_in=False)
    assert cli_accounts.signed_in(_CLI, one) is True
    assert cli_accounts.signed_in(_CLI, two) is False
    # agy ignores the unified file without its marker.
    unified = _token(two_folder).with_name("antigravity-oauth-token-unified")
    unified.parent.mkdir(parents=True, exist_ok=True)
    unified.write_text("made up")
    assert cli_accounts.signed_in(_CLI, two) is False
    unified.with_name(antigravity_sign_in.TOKEN_MARKER).touch()
    assert cli_accounts.signed_in(_CLI, two) is True
    assert not _starts(agy)


async def test_a_sign_out_removes_only_that_accounts_token(agy: Path) -> None:
    """The other accounts keep their sign-in, and ``agy logout`` never runs.

    Args:
        agy: The log of the starts.
    """
    (one, one_folder), (two, two_folder) = _add(), _add()
    _token(_first_profile()).parent.mkdir(parents=True)
    _token(_first_profile()).write_text("made up")
    await cli_accounts.sign_out(_CLI, two)
    assert not _token(two_folder).exists()
    assert two_folder.is_dir()
    assert _token(one_folder).exists()
    assert _token(_first_profile()).exists()
    assert cli_accounts.signed_in(_CLI, one) is True
    assert cli_accounts.signed_in(_CLI, two) is False
    assert not _starts(agy)


@pytest.mark.parametrize("subagent", [False, True])
async def test_a_signed_out_account_opens_no_browser_in_a_turn(agy: Path, tmp_path: Path, subagent: bool) -> None:
    """A signed-out ``agy acp`` opens a browser at its start, so it must not start.

    Args:
        agy: The log of the starts.
        tmp_path: Holds the chat.
        subagent: Whether a subagent runs the turn.
    """
    account, _ = _add(signed_in=False)
    with pytest.raises(ServiceError, match="signed out"):
        await _send(_chat(tmp_path / "chat"), account, subagent=subagent)
    assert not _starts(agy)


async def test_the_model_list_of_a_signed_out_account_starts_nothing(agy: Path) -> None:
    """The model menu asks for a sign-in; it does not open one for the added account.

    Args:
        agy: The log of the starts.
    """
    account, _ = _add(signed_in=False)
    assert isinstance(await antigravity.PROVIDER.list_account_models(account), SignedOutModels)
    assert not _starts(agy)


async def test_the_login_terminal_signs_in_to_the_accounts_profile(agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each account's login command names its own profile and gets no saved key.

    Args:
        agy: The log of the starts.
        monkeypatch: Records the command in place of a terminal.
    """
    ran: list[tuple[list[str], dict[str, str]]] = []

    async def run(_session: Any, env: dict[str, str], argv: list[str]) -> None:
        """Record the command.

        Args:
            _session: The sign-in.
            env: The environment.
            argv: The command.
        """
        ran.append((argv[1:], env))

    monkeypatch.setattr(host_login, "_run_command", run)
    account, folder = _add(signed_in=False)
    await host_login._start_cli_terminal(host_login._Session(_CLI))
    await host_login._start_cli_terminal(host_login._Session(f"{_CLI}@{account}"))
    for (argv, env), profile in zip(ran, (_first_profile(), folder), strict=True):
        assert argv == ["acp", "--gemini-dir", str(profile), "--app-data-dir", "antigravity-acp", "--login"]
        assert env["GEMINI_HOME"] == str(profile)
        assert "GEMINI_API_KEY" not in env
    assert not _starts(agy)


def test_the_usage_of_each_account_is_unknown(agy: Path) -> None:
    """``agy usage`` ignores the profile, so no account shows the usage of another one.

    Args:
        agy: The log of the starts.
    """
    account, _ = _add()
    usage = cli_quota.used_up_accounts(settings, cli_accounts.accounts(_CLI))
    assert usage == {cli_accounts.FIRST: None, account: None}
    assert not _starts(agy)


def test_the_account_switch_is_on_until_the_user_turns_it_off(agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Antigravity has the same switch as the other CLIs with accounts.

    Args:
        agy: The fake CLI's state.
        monkeypatch: Saves the user's choice.
    """
    assert cli_settings.switches_accounts(_CLI) is True
    monkeypatch.setattr(cli_settings, "value_for", lambda _provider, _key: False)
    assert cli_settings.switches_accounts(_CLI) is False
