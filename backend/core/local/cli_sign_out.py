"""Sign out the CLIs that have one account only, with each vendor's own sign-out.

This also covers the CLI's own account of Pi, OpenCode and fx, whose added accounts sign out through
:mod:`core.local.cli_accounts`, as all accounts of Claude Code and Codex do. An agent from the registry
(``acp:...``) signs out with the protocol's ``logout`` when it takes one, and Skynet removes the keys it holds for it.
The chat engine asks the agent first, because it runs the agent and knows whether it takes ``logout``.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from core.config import settings
from core.local import cli_accounts, cli_session, cli_settings, host_login_flows, wsl_engine
from core.local.chat_providers import acp_registry, antigravity_sign_in, kept_clis, registry
from core.local.chat_providers.acp import AcpError
from core.local.claude_code import find_cli
from core.local.cli_accounts import FIRST, AccountError, run_on_windows
from core.local.cli_login import sign_out_cli
from core.local.t3 import accounts as engine_accounts
from core.local.t3.accounts import engine_account
from core.local.t3.client import T3DisconnectedError, T3EngineError
from core.local.t3.engine import get_engine
from core.local.terminal import shell_env
from core.platform_compat import IS_WINDOWS

_SECONDS = 30.0
# T3's limit for the protocol's ``logout``.
_ACP_SECONDS = 60.0
# ``kiro-cli logout``: kiro.dev/docs/reference/cli-commands. ``muse logout``: dev.meta.ai/docs/muse-code/auth.
_COMMANDS = {
    "kiro": ("kiro-cli", {"KIRO_NO_AUTO_UPDATE": "1"}),
    "muse": ("muse", {"MUSE_NO_AUTO_UPDATE": "1"}),
}
_OWN_ACCOUNTS = ("pi", "opencode", "fx")
_NOT_IN_LINUX = "Skynet cannot sign this CLI out in the Linux system. Sign out in a terminal of that system."
_FAILED = "The sign-out did not work. Try again, or sign out in a terminal."


class SignOutError(Exception):
    """A CLI that stays signed in. The text is for the user."""


def can_sign_out(provider_id: str) -> bool:
    """Tell whether Skynet has a proven way to sign this provider out.

    Args:
        provider_id: The chat provider.

    Returns:
        Whether it has. For Antigravity only while a Google sign-in that Skynet made is there to remove.
    """
    if provider_id == "antigravity":
        # A saved key is not a sign-in that a sign-out can end.
        return (
            antigravity_sign_in.sign_in_method().kind.startswith("oauth")
            and cli_session.ready("antigravity", settings, first_account=True) is True
        )
    if provider_id.startswith("acp:"):
        return provider_id in acp_registry.LOGOUT_AGENTS or cli_settings.has_keys(provider_id)
    return provider_id in _COMMANDS or provider_id == "copilot" or provider_id in _OWN_ACCOUNTS


async def engine_can_sign_out(provider_id: str) -> bool:
    """Tell whether the chat engine can sign a registry agent out.

    Args:
        provider_id: The chat provider.

    Returns:
        Whether it can. ``False`` for the other CLIs, and when the engine does not run or does not answer.
    """
    if not provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
        return False
    account = engine_account(provider_id)
    try:
        rows = await get_engine().client().call("providers", "list")
    except T3EngineError:
        return False
    return any(row["account"] == account and row["canSignOut"] for row in rows)


async def sign_out(provider_id: str) -> None:
    """Sign a CLI out and stop the processes that its chats keep, because they hold the old login.

    Args:
        provider_id: The chat provider.

    Raises:
        SignOutError: There is no proven way, a variable's value cannot be read, or the CLI stays signed in.
    """
    if wsl_engine.is_on():
        await _in_linux(provider_id)
        return
    by_engine = await engine_can_sign_out(provider_id)
    if not by_engine and not await asyncio.to_thread(can_sign_out, provider_id):
        raise SignOutError("Skynet cannot sign this CLI out. Sign out in the CLI itself.")
    if not by_engine:
        try:
            await asyncio.to_thread(cli_accounts.check_env_secrets, provider_id, retry=True)
        except AccountError as error:
            raise SignOutError(
                f"The value of {error.name} cannot be read from its secret source. Unlock the source and try again."
            ) from None
    # The engine stops its own CLIs when it does the sign-out itself.
    async with contextlib.nullcontext() if by_engine else engine_accounts.held_off(provider_id):
        if provider_id in _OWN_ACCOUNTS:
            await _own_account(provider_id)
            return
        # A CLI that still runs could write its login again.
        await kept_clis.stop_provider(provider_id)
        try:
            if provider_id == "antigravity":
                await _antigravity()
            elif provider_id == "copilot":
                await _copilot()
            elif provider_id.startswith("acp:"):
                await _acp(provider_id, by_engine=by_engine)
            else:
                await asyncio.to_thread(_command, provider_id)
        finally:
            cli_session.forget()
            # A turn that read the old login before the sign-out must not keep its CLI.
            await kept_clis.stop_provider(provider_id)


async def _in_linux(provider_id: str) -> None:
    """Sign a CLI out with the engine, which runs in a Linux system. The same CLI of Windows stays as it is.

    Args:
        provider_id: The chat provider.

    Raises:
        SignOutError: The engine has no sign-out for this CLI, or the CLI stays signed in.
    """
    try:
        client = get_engine().client()
        row = await engine_accounts.read_row(client, provider_id)
        if not row or not row["canSignOut"]:
            raise SignOutError(_NOT_IN_LINUX)
        # This ends the CLIs of its chats. The engine runs no sign-out for an account that is off.
        async with engine_accounts.held_off(provider_id):
            pass
        await client.call("providers", "signOut", row["account"])
        row = await engine_accounts.read_row(client, provider_id)
    except (T3EngineError, AccountError) as exc:
        raise SignOutError(_FAILED) from exc
    if row and row["signIn"] == "signed_in":
        raise SignOutError(_FAILED)
    if provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
        await _clear_keys(provider_id)


async def _clear_keys(provider_id: str) -> None:
    """Remove the keys that Skynet holds for a registry agent.

    Args:
        provider_id: The agent's chat provider.

    Raises:
        SignOutError: The keys are still there.
    """
    try:
        await asyncio.to_thread(cli_settings.clear_keys, provider_id)
    except (cli_settings.CliSettingsError, OSError) as exc:
        raise SignOutError(_FAILED) from exc


async def _own_account(provider_id: str) -> None:
    """Sign out the CLI's own account of a CLI that can have several.

    Args:
        provider_id: ``pi``, ``opencode`` or ``fx``.

    Raises:
        SignOutError: The CLI is not installed, or still keeps a sign-in.
    """
    try:
        await cli_accounts.sign_out(provider_id, FIRST, own=True)
    except AccountError as error:
        if error.reason == "not_installed":
            raise SignOutError("This CLI is not installed.") from error
        raise SignOutError("The CLI still keeps a sign-in or a saved key. Remove it in a terminal.") from error


async def _acp(provider_id: str, *, by_engine: bool) -> None:
    """Remove the keys that Skynet holds for a registry agent, and send ``logout`` to an agent that takes it.

    Args:
        provider_id: The agent's chat provider.
        by_engine: Whether the chat engine sends the ``logout``, to the agent that its chats use.

    Raises:
        SignOutError: The agent does not answer, or refuses.
    """
    if by_engine:
        try:
            await get_engine().client().call("providers", "signOut", engine_account(provider_id))
        except T3DisconnectedError as exc:
            raise SignOutError(_FAILED) from exc
        except T3EngineError as exc:
            raise SignOutError("This agent could not sign out. Sign out in the agent itself.") from exc
    elif provider_id in acp_registry.LOGOUT_AGENTS and provider_id in registry.PROVIDERS:
        # With a sign-in method, the start would send ``authenticate``, which can open a browser.
        agent: Any = registry.PROVIDERS[provider_id]
        probe = type("_Logout", (agent._session_class,), {"auth_method": None})()
        with tempfile.TemporaryDirectory(prefix="skynet-acp-logout-", ignore_cleanup_errors=True) as folder:
            try:
                async with asyncio.timeout(_ACP_SECONDS):
                    await probe._start(Path(folder), {})
                    await probe._request("logout", {}, None)
            except TimeoutError as exc:
                raise SignOutError("The agent did not finish signing out in time.") from exc
            except (AcpError, OSError) as exc:
                raise SignOutError("This agent could not sign out. Sign out in the agent itself.") from exc
            finally:
                await asyncio.shield(probe.close())
    await _clear_keys(provider_id)


def _command(provider_id: str) -> None:
    """Run a CLI's sign-out command. Its output can name the account, so it is never read back or logged.

    Args:
        provider_id: ``kiro`` or ``muse``.

    Raises:
        SignOutError: The CLI is not installed, the command fails, or another sign-in stays.
    """
    name, extra = _COMMANDS[provider_id]
    binary = find_cli(name)
    if binary is None:
        raise SignOutError("This CLI is not installed.")
    argv = [binary, "logout"]
    env = shell_env(extra, provider_id=provider_id)
    try:
        if IS_WINDOWS:
            ended = run_on_windows(argv, env, _SECONDS)
        else:
            ended = subprocess.run(
                argv,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_SECONDS,
                check=False,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SignOutError(_FAILED) from exc
    if ended.returncode != 0:
        raise SignOutError(_FAILED)
    # Muse has no status command, and its sign-out leaves a key from the environment in use.
    if provider_id == "muse" and env.get("META_API_KEY"):
        raise SignOutError("Muse still uses META_API_KEY. Remove that variable to sign out.")
    if provider_id == "kiro":
        cli_session.forget()
        if cli_session.chat_sign_in("kiro") is True:
            raise SignOutError("Kiro is still signed in. Remove KIRO_API_KEY, or sign out in a terminal.")


async def _copilot() -> None:
    """Remove the login that Copilot saved, with the ``account.logoutCurrent`` request of its headless runtime.

    Copilot has no sign-out command for a terminal. A login of the GitHub CLI or of a token is not
    Copilot's to remove, so it stays.

    Raises:
        SignOutError: The CLI is not installed, does not answer, or uses a login that is not its own.
    """
    binary = await asyncio.to_thread(find_cli, "copilot")
    if binary is None:
        raise SignOutError("This CLI is not installed.")
    env = shell_env(provider_id="copilot")
    for dropped in ("COPILOT_ASSISTED_APPROVAL", "ELECTRON_RUN_AS_NODE"):
        env.pop(dropped, None)
    with tempfile.TemporaryDirectory(prefix="skynet-copilot-logout-", ignore_cleanup_errors=True) as folder:
        argv = [binary, "--headless", "--no-auto-update", "--stdio"]
        try:
            async with asyncio.timeout(_SECONDS):
                proc = await host_login_flows._spawn(argv, env, folder)
                rpc = host_login_flows._Rpc(proc, framed=True)
                try:
                    await rpc.request("connect", {})
                    status = await rpc.request("auth.getStatus", {})
                    if not isinstance(status, dict):
                        raise SignOutError(_FAILED)
                    if not status.get("isAuthenticated"):
                        return
                    if status.get("authType") != "user":
                        raise SignOutError(
                            "Copilot uses a token or the GitHub CLI's sign-in. Remove it there to sign out."
                        )
                    if await rpc.request("account.logoutCurrent", {}) is not True:
                        raise SignOutError(_FAILED)
                finally:
                    await asyncio.shield(host_login_flows._stop(proc))
                    await rpc.close()
        except (TimeoutError, host_login_flows.FlowError, host_login_flows._RpcError) as exc:
            raise SignOutError(_FAILED) from exc


async def _antigravity() -> None:
    """Sign Antigravity out as the Usage tab does: the sign-ins that Skynet made go.

    Raises:
        SignOutError: A sign-in is still there.
    """
    try:
        answer = await asyncio.to_thread(cli_session.sign_out_state, "antigravity", settings, sign_out_cli)
    finally:
        antigravity_sign_in.SIGN_IN.lost(signed_out=True)
    if answer["status"] == "mac_signed_in":
        raise SignOutError(_FAILED)
