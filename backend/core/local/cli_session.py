"""Tell whether the CLI accounts that the user's chats on this Mac use are signed in.

A run and a chat start the CLI on the Mac itself, so the CLI is the only owner of
its login. This module reads only the state of that login. It never copies a login
to a sandbox. Nothing here logs a login or returns it from a route.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from ..config import Settings
from ..platform_compat import IS_WINDOWS
from . import cli_accounts, cli_login_folders, cli_secrets
from .chat_providers import antigravity_sign_in
from .claude_chrome import forget_sign_ins, mac_signed_in
from .claude_code import find_cli
from .cli_accounts import FIRST, AccountError, CliAccount
from .cli_catalog import CLI_PROVIDER_IDS, CliProvider
from .cli_login_folders import claude_login_token
from .cli_probe import cli_folder_env
from .terminal import shell_env

_STATUS_KEEP_SECONDS = 60.0
# The user can sign in in another terminal at any time, so every other answer serves only one screen.
_NOT_SIGNED_IN_KEEP_SECONDS = 3.0
_KIRO_SECONDS = 10.0
_AGY_MARKER = antigravity_sign_in.TOKEN_MARKER
_AGY_TOKENS = antigravity_sign_in.TOKEN_NAMES

# A Codex status check starts a process, so an answer stays for a minute.
_codex_answers: dict[tuple[str, str | None], tuple[float, bool]] = {}
_kiro_answers: list[tuple[float, bool | None]] = []


def forget() -> None:
    """Forget every kept answer about the sign-ins on this Mac, after a sign-in or a sign-out."""
    _codex_answers.clear()
    _kiro_answers.clear()
    forget_sign_ins()


cli_login_folders.login_change_listeners.append(forget)
cli_accounts.login_change_listeners.append(lambda _provider, _account: forget())


def _applies(settings: Settings) -> bool:
    """Tell whether runs of this app can use a sign-in of this Mac.

    Args:
        settings: The app's settings.

    Returns:
        Whether the app is local, with Apple container VMs and a state folder.
    """
    return bool(
        settings.local_mode and settings.local_state_dir and settings.local_sandbox_provider == "apple_container"
    )


def _default_account(cli: CliProvider) -> CliAccount:
    """Return the account that new chats use.

    Args:
        cli: The CLI.

    Returns:
        The account; the first one for a CLI with one account only.

    Raises:
        AccountError: The list of accounts cannot be read.
    """
    listed = cli_accounts.accounts(CLI_PROVIDER_IDS[cli])
    return next((account for account in listed if account.default), listed[0])


def _agy_data() -> Path | None:
    """Return the data folder of the profile that Antigravity chats sign in to.

    Returns:
        The folder that ``chat_providers.antigravity`` makes, or ``None`` with no state folder.
    """
    root = cli_accounts.settings.local_state_dir
    return Path(root) / "chat-providers" / "antigravity" / "antigravity-acp" if root else None


def _agy_token() -> Path | None:
    """Return the token file that Antigravity chats use now.

    Returns:
        The file, or ``None`` when no Google account is signed in there.
    """
    data = _agy_data()
    return antigravity_sign_in.token_file(data) if data is not None else None


def _agy_ready() -> bool | None:
    """Tell whether a run can use the sign-in of the Antigravity chats.

    Returns:
        ``None`` when nobody is signed in there. ``False`` for a Google Cloud project with no key, because
        that sign-in is the user's whole Google Cloud login, which must not go into a VM.
    """
    method = antigravity_sign_in.sign_in_method()
    if method.kind in ("gemini-api-key", "agent-platform"):
        if method.has_key:
            return True
        return False if method.ready else None
    return True if _agy_token() else None


def chat_sign_in(provider_id: str, account_id: str | None = None) -> bool | None:
    """Tell whether an account of a CLI is signed in on this Mac. It reads no credential.

    Args:
        provider_id: The chat provider, such as ``codex-cli`` or ``acp:auggie``.
        account_id: The account, or ``None`` for the one that new chats use.

    Returns:
        The answer, or ``None`` when Skynet cannot tell without a start of the CLI.

    Raises:
        AccountError: The CLI is not installed, or its list of accounts cannot be read.
    """
    if provider_id == "antigravity":
        account_id = account_id or cli_accounts.choose(provider_id).id
        if account_id != FIRST:
            return cli_accounts.own_sign_in(provider_id, account_id)
        if antigravity_sign_in.SIGN_IN.proven:
            return True
        # Every method shares one profile, so an old token of the personal account can lie beside another method.
        return antigravity_sign_in.sign_in_method().kind == "oauth-personal" and _agy_token() is not None
    if provider_id == "kiro":
        return _kiro_signed_in()
    if provider_id not in cli_accounts.VENDORS:
        return None
    account_id = account_id or cli_accounts.choose(provider_id).id
    if provider_id == "claude-code":
        if mac_signed_in(cli_accounts.folder_env(provider_id, account_id)):
            return True
        return account_id == FIRST and bool(claude_login_token(cli_accounts.settings))
    return _codex_signed_in(account_id) if provider_id == "codex-cli" else None


def _codex_signed_in(account_id: str) -> bool:
    """Ask Codex whether an account is signed in. "Signed in" stays for a minute, every other answer for a moment.

    Args:
        account_id: The account.

    Returns:
        Whether it is.

    Raises:
        AccountError: The CLI is not installed, or the account is gone.
    """
    key = (account_id, cli_folder_env("CODEX_HOME").get("CODEX_HOME"))
    asked, signed_in = _codex_answers.get(key, (None, False))
    keep = _STATUS_KEEP_SECONDS if signed_in else _NOT_SIGNED_IN_KEEP_SECONDS
    if asked is None or time.monotonic() - asked > keep:
        signed_in = cli_accounts.own_sign_in("codex-cli", account_id) is True
        _codex_answers[key] = (time.monotonic(), signed_in)
    return signed_in


def _kiro_signed_in() -> bool | None:
    """Ask Kiro whether it is signed in. "Signed in" stays for a minute, every other answer for a moment.

    Returns:
        The answer, or ``None`` when Kiro gave none.
    """
    for asked, answer in _kiro_answers[:]:
        if time.monotonic() - asked <= (_STATUS_KEEP_SECONDS if answer else _NOT_SIGNED_IN_KEEP_SECONDS):
            return answer
    answer = _ask_kiro()
    _kiro_answers[:] = [(time.monotonic(), answer)]
    return answer


def _ask_kiro() -> bool | None:
    """Run ``kiro-cli whoami`` and read its answer by the rules of T3 Code. Never log its output.

    Returns:
        ``True`` on success, ``False`` when Kiro names no account, or ``None`` for every other end.
    """
    binary = find_cli("kiro-cli")
    if binary is None:
        return None
    argv = [binary, "whoami", "--format", "json"]
    # A command this short can end while Kiro replaces its own program, which breaks the update.
    try:
        env = shell_env({"KIRO_NO_AUTO_UPDATE": "1"}, provider_id="kiro")
    except cli_secrets.UnreadableSecretError:
        return None
    try:
        if IS_WINDOWS:
            ended = cli_accounts.run_on_windows(argv, env, _KIRO_SECONDS, subprocess.PIPE, subprocess.PIPE)
        else:
            ended = subprocess.run(
                argv,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=_KIRO_SECONDS,
                check=False,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if ended.returncode == 0:
        return True
    return False if '"account":null' in "".join((ended.stdout or "").split()) else None


def ready(cli: CliProvider, settings: Settings, *, first_account: bool = False) -> bool | None:
    """Tell whether a local run can use the chats' sign-in on this Mac. It reads no credential.

    Args:
        cli: The CLI.
        settings: The app's settings.
        first_account: Ask about the CLI's own account on this Mac, not about the default account.

    Returns:
        ``True`` when it can. ``False`` when the account that the chats use cannot run. ``None`` when a
        run uses the login made in Skynet.
    """
    if not _applies(settings):
        return None
    if cli == "antigravity":
        return _agy_ready()
    provider = CLI_PROVIDER_IDS[cli]
    try:
        account_id = FIRST if first_account else _default_account(cli).id
        folder = cli_accounts.folder_env(provider, account_id)
        signed_in = mac_signed_in(folder) if cli == "claude" else _codex_signed_in(account_id)
    except AccountError as error:
        # With no CLI on the Mac there are no chats to follow.
        return None if first_account or error.reason == "not_installed" else False
    if signed_in:
        return True
    return None if account_id == FIRST else False


def login_folder_state(
    cli: CliProvider, settings: Settings, read: Callable[[CliProvider, Settings], dict[str, str]], *, runs: bool
) -> dict[str, str]:
    """Report the sign-in that local runs can use: the one on this Mac, or the one made in Skynet.

    Args:
        cli: The CLI.
        settings: The app's settings.
        read: Reads the login made in Skynet.
        runs: Ask about the default account, which a run uses, not about the first account.

    Returns:
        ``{status}`` from ``read``, or ``signed_in`` with ``source`` ``mac`` for the sign-in on this Mac.
    """
    if cli_login_folders.signing_in(cli):
        return read(cli, settings)
    answer = ready(cli, settings, first_account=not runs)
    if answer:
        return {"status": "signed_in", "source": "mac"}
    if runs and answer is False:
        return {"status": "signed_out"}
    return read(cli, settings)


def sign_out_state(
    cli: CliProvider, settings: Settings, sign_out: Callable[[CliProvider, Settings], dict[str, str]]
) -> dict[str, str]:
    """Clear the sign-ins that Skynet made, and report whether the CLI on this Mac is still signed in.

    Skynet never signs the user's own CLI out, because other programs use it.

    Args:
        cli: The CLI.
        settings: The app's settings.
        sign_out: Clears the login made in Skynet for runs.

    Returns:
        ``{status}`` from ``sign_out``, or ``mac_signed_in`` when chats and runs still have the sign-in on this
        Mac, or a saved Antigravity key.
    """
    forgotten = cli == "antigravity" and _applies(settings) and forget_antigravity_login()
    answer = sign_out(cli, settings)
    forget()
    if ready(cli, settings, first_account=True):
        return {"status": "mac_signed_in"}
    if forgotten and not cli_login_folders.uses_login_folder(cli, settings):
        # With no login for runs, ``sign_out`` has nothing to clear and answers ``error``.
        return {"status": "signed_out"}
    return answer


def forget_antigravity_login() -> bool:
    """Delete the Google sign-in in the profile of the Antigravity chats, which only Skynet uses.

    Returns:
        Whether there was one.
    """
    data = _agy_data()
    if data is None or _agy_token() is None:
        return False
    antigravity_sign_in.forget_token(data)
    return True
