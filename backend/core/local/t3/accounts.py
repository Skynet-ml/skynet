"""Give Skynet's CLI accounts and CLI settings to the local chat engine.

Skynet keeps the list of CLIs, accounts and settings. The engine gets each account as one of its own accounts, which
names the same CLI folder. So a present sign-in works in the engine, and nothing here reads or copies a sign-in.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shlex
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any
from uuid import uuid4

from ...config import settings
from ...safe_paths import replace_file
from .. import cli_accounts, cli_quota, cli_settings, wsl_engine
from ..chat_providers import acp_registry, registry
from ..cli_accounts import FIRST
from ..cli_probe import cli_folder_env
from .client import T3Client, T3EngineError, T3InvalidError, T3NotFoundError

logger = logging.getLogger(__name__)

# The engine's driver of each built-in CLI. It is also the id of the CLI's own account, as in the engine's defaults.
_DRIVERS = {
    "claude-code": "claudeAgent",
    "codex-cli": "codex",
    "copilot": "githubCopilot",
    "antigravity": "antigravity",
    "opencode": "opencode",
    "fx": "fx",
    "kiro": "kiro",
    "muse": "muse",
    "pi": "pi",
}
# Only the engine runs this one. The user signs in to it in the engine, so no CLI, account list or setting is here.
CURSOR = "cursor"
_ACP_DRIVER = "acpRegistry"
_ACP_ACCOUNT = "acp-"
# These two take the account's folder as a setting; the other CLIs take it from the environment.
_HOME_VARIABLES = {"claude-code": "CLAUDE_CONFIG_DIR", "codex-cli": "CODEX_HOME"}
# The sign-ins of Antigravity that use the saved key.
_KEY_SIGN_INS = frozenset({"gemini-api-key", "agent-platform"})
_MAX_ACCOUNT = 64
_ADDED_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class EngineAccount:
    """One account of a CLI and its id in the engine."""

    provider_id: str
    account_id: str
    engine_id: str


class _Saved:
    """What the engine of one client already has, so a sync saves only the changes."""

    client: T3Client | None = None
    specs: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    # The folders that the Linux system of WSL made or checked. Each check starts a process.
    folders: dict[str, dict[str, str]] = {}


# The projects whose own rule for an account is off for a sign-out.
_OFF_FILE = "accounts-off-in-projects.json"
# One sync at a time: two would save the same account twice.
_lock = asyncio.Lock()


def engine_account(provider_id: str, account_id: str = FIRST) -> str:
    """Return the engine's id of an account. The frontend builds the same id (``local-runtime/lib/engine-accounts.ts``).

    Args:
        provider_id: Skynet's provider id, such as ``claude-code`` or ``acp:factory-droid``.
        account_id: Skynet's account id.

    Returns:
        The id, such as ``claudeAgent`` or ``codex-<account id>``.

    Raises:
        ValueError: For a provider that the engine does not have.
    """
    if provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
        agent = provider_id.removeprefix(acp_registry.PROVIDER_ID_PREFIX)
        base = _ACP_ACCOUNT + re.sub(r"[^a-zA-Z0-9_-]", "-", agent)
    elif provider_id in _DRIVERS:
        base = _DRIVERS[provider_id]
    elif provider_id == CURSOR:
        base = CURSOR
    else:
        raise ValueError(f"The engine has no provider {provider_id}.")
    return base[:_MAX_ACCOUNT] if account_id == FIRST else f"{base[: _MAX_ACCOUNT - 33]}-{account_id}"


def provider_of(engine_id: str) -> str | None:
    """Return the CLI of an engine account, without the part that names the account.

    Args:
        engine_id: The engine's account id.

    Returns:
        Skynet's provider id, ``acp`` for an agent of the registry, or ``None`` for an account that Skynet did not make.
    """
    if engine_id.startswith(_ACP_ACCOUNT):
        return "acp"
    base, _, added = engine_id.rpartition("-")
    driver = base if _ADDED_ID.fullmatch(added) else engine_id
    return next((provider_id for provider_id, name in _DRIVERS.items() if name == driver), None)


def _is_ours(engine_id: str) -> bool:
    """Tell whether Skynet made an engine account, so a sync may remove it.

    Args:
        engine_id: The engine's account id.

    Returns:
        Whether it is an added account or an ACP agent. The first account of a built-in CLI always stays.
    """
    return engine_id.startswith(_ACP_ACCOUNT) or bool(_ADDED_ID.fullmatch(engine_id.rpartition("-")[2]))


def limits_reset(engine_id: str) -> None:
    """Forget the old limits of an account whose reset the engine used.

    Args:
        engine_id: The engine's id of a Claude Code or Codex account.
    """
    for provider_id in _HOME_VARIABLES:
        base, account_id = _DRIVERS[provider_id], engine_id.rpartition("-")[2]
        if engine_id == base:
            account_id = FIRST
        elif engine_account(provider_id, account_id) != engine_id:
            continue
        cli_accounts.clear_limit(provider_id, account_id)
        cli_quota.forget_quota(provider_id, account_id)


def _usable(path: str | None) -> bool:
    """Tell whether the engine can open a program or a folder from the user's settings.

    Args:
        path: The path, if the user set one.

    Returns:
        False for no path, and for a path of Windows when the engine runs in WSL. The CLI then has its own default.
    """
    if not path:
        return False
    return not wsl_engine.is_on() or not ("\\" in path or PureWindowsPath(path).drive)


def _acp_config(provider_id: str) -> dict[str, Any] | None:
    """Return the engine's settings of an ACP agent.

    Args:
        provider_id: The provider.

    Returns:
        The agent of the registry, or the command of the user's own agent; ``None`` for an unknown agent.
    """
    agent_id = provider_id.removeprefix(acp_registry.PROVIDER_ID_PREFIX)
    if not agent_id.startswith(acp_registry.LOCAL_AGENT_PREFIX):
        program = cli_settings.engine_program(provider_id)
        # The engine then runs the user's program with the arguments of the registry.
        own = {"commandPath": program} if program else {}
        return {"source": "registry", "agentId": agent_id, **own}
    provider = registry.PROVIDERS.get(provider_id)
    agent = provider.agent() if isinstance(provider, acp_registry.RegistryProviderFactory) else None
    if agent is None:
        return None
    local = agent["distribution"]["local"]
    if not _usable(local["command"]):
        return None
    return {
        "source": "local",
        "agentId": agent_id,
        "commandPath": local["command"],
        "commandArgs": list(local["args"]),
    }


def _claude_launch_args(saved: Mapping[str, Any]) -> str:
    """Return the launch flags of Claude Code, with the settings that the engine takes only as flags.

    Args:
        saved: The user's settings of Claude Code.

    Returns:
        The user's flags, then the extra folders and the Chrome setting.
    """
    flags = cli_settings.launch_flags("claude-code")
    # This computer cannot look at a folder in Linux.
    folders = [folder for folder in saved.get("extraFolders") or [] if wsl_engine.is_on() or Path(folder).is_dir()]
    extra = [f"--add-dir={folder}" for folder in folders if _usable(folder)]
    variables = {**cli_settings.plain_env("claude-code"), **cli_settings.env_references("claude-code")}
    chosen = {"--chrome", "--no-chrome"} & set(flags) or "CLAUDE_CODE_ENABLE_CFC" in variables
    # Without a flag the engine turns Chrome on by itself. The user's own flag or variable wins over the setting.
    if saved.get("chrome") is False and not chosen:
        extra.append("--no-chrome")
    return " ".join([*filter(None, [saved.get("launchFlags")]), *map(shlex.quote, extra)])


def _folder_env(provider_id: str, account_id: str) -> dict[str, str]:
    """Return the variables that give an account its own folder, as :func:`cli_accounts.engine_folder_env`.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The variables. WSL answers only one time for each account and engine.
    """
    if not wsl_engine.is_on():
        return cli_accounts.engine_folder_env(provider_id, account_id)
    engine_id = engine_account(provider_id, account_id)
    if engine_id not in _Saved.folders:
        _Saved.folders[engine_id] = cli_accounts.engine_folder_env(provider_id, account_id)
    return _Saved.folders[engine_id]


def _config(provider_id: str, account_id: str) -> dict[str, Any] | None:
    """Return the engine's settings of one account.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The settings, or ``None`` when the engine cannot run the provider.
    """
    saved = cli_settings.settings_for(provider_id).values
    config: dict[str, Any] = {"customModels": list(saved.get("customModels") or [])}
    if provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
        acp = _acp_config(provider_id)
        return None if acp is None else {**acp, **config}
    program = cli_settings.engine_program(provider_id)
    if program:
        config["binaryPath"] = program
    variable = _HOME_VARIABLES.get(provider_id)
    if variable is not None:
        folders = cli_folder_env(variable) if account_id == FIRST else _folder_env(provider_id, account_id)
        if _usable(folders.get(variable)):
            config["homePath"] = folders[variable]
    launch_args = _claude_launch_args(saved) if provider_id == "claude-code" else saved.get("launchFlags")
    if launch_args:
        config["launchArgs"] = launch_args
    if provider_id == "claude-code":
        config["autoCompactWindow"] = str(saved.get("autoCompactTokens") or cli_settings.AUTO_COMPACT_DEFAULT)
    # The user's own server has the sign-in of its own data folder, so an added account needs its own server.
    if provider_id == "opencode" and account_id == FIRST and saved.get("serverUrl"):
        config["serverUrl"] = saved["serverUrl"]
        config["serverPassword"] = cli_settings.secret_for(provider_id, "serverPassword") or ""
    if provider_id == "antigravity":
        # The engine has no list of the user's own models for this CLI.
        del config["customModels"]
        names = {"signInType": "authMethod", "gcpProject": "gcpProject", "gcpLocation": "gcpLocation"}
        config.update({name: saved[key] for key, name in names.items() if saved.get(key)})
        if saved.get("signInType") in _KEY_SIGN_INS:
            config["apiKey"] = cli_settings.secret_for(provider_id, "apiKey") or ""
    return config


def _spec(provider: dict[str, Any], account: cli_accounts.CliAccount | None) -> dict[str, Any] | None:
    """Describe one account as the engine saves it.

    Args:
        provider: The provider's row of :func:`registry.provider_list`.
        account: The account, or ``None`` for the one account of a CLI that has no list.

    Returns:
        The account, or ``None`` when the engine cannot run it.
    """
    provider_id = provider["id"]
    account_id = account.id if account else FIRST
    config = _config(provider_id, account_id)
    if config is None:
        return None
    environment: dict[str, Any] = {**cli_settings.plain_env(provider_id), **cli_settings.env_references(provider_id)}
    if account is not None and provider_id not in _HOME_VARIABLES:
        # The account's folder comes last: a variable of the user must not move the account to another sign-in.
        environment.update(_folder_env(provider_id, account_id))
    return {
        "account": engine_account(provider_id, account_id),
        "driver": _DRIVERS.get(provider_id, _ACP_DRIVER),
        "name": provider.get("label") or provider["name"],
        "enabled": bool(provider["enabled"]) and not (account and account.paused),
        "config": config,
        # The engine itself reads the value of a place in a password manager, when it starts the CLI.
        "environment": [
            {"name": name, "value": value, "secret": isinstance(value, dict)} for name, value in environment.items()
        ],
    }


def _specs(providers: list[dict[str, Any]]) -> tuple[list[tuple[EngineAccount, dict[str, Any]]], set[str]]:
    """Describe every account of the CLIs that the engine can run.

    Args:
        providers: The rows of :func:`registry.provider_list`.

    Returns:
        Each account with what the engine saves for it, in the user's order, and the engine's ids of the accounts
        whose folder the Linux system did not give now.

    Raises:
        AccountError: ``unreadable`` when the account list is damaged; then no account may change.
    """
    found = []
    unknown = set()
    for provider in providers:
        provider_id = provider["id"]
        if provider_id not in _DRIVERS and not provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
            continue
        rows = cli_accounts.accounts(provider_id) if provider_id in cli_accounts.VENDORS else [None]
        for row in rows:
            try:
                spec = _spec(provider, row)
            except cli_accounts.AccountError as error:
                if error.reason != "not_available":
                    raise
                # Without its folder the CLI would use the sign-in of another account.
                logger.warning("An added %s account has no folder in the Linux system.", provider_id)
                unknown.add(engine_account(provider_id, row.id if row else FIRST))
                continue
            if spec is not None:
                found.append((EngineAccount(provider_id, row.id if row else FIRST, spec["account"]), spec))
    return found, unknown


async def _own_projects(client: T3Client, engine_id: str) -> list[str]:
    """Find the projects that keep an account on by their own rules, while it is off in general.

    T3 keeps the CLIs of an account that one project turns on (``ProviderInstanceRegistryHydration.ts``).

    Args:
        client: The client of the engine.
        engine_id: The engine's id of the account.

    Returns:
        The folders of the projects that have chats.
    """
    folders = {chat["folder"] for chat in await client.call("threads", "list")}
    states = {folder: await client.call("projectRules", "get", folder) for folder in sorted(folders)}
    return [folder for folder, state in states.items() if state["rules"]["accounts"].get(engine_id)]


async def _switch_in_project(client: T3Client, folder: str, engine_id: str, *, on: bool) -> None:
    """Turn an account on or off in one project.

    Args:
        client: The client of the engine.
        folder: The project.
        engine_id: The engine's id of the account.
        on: Whether the project can use it.
    """
    await client.call("projectRules", "change", folder, {"set": {"accounts": {engine_id: on}}})


def _read_off() -> dict[str, list[str]]:
    """Read the projects that wait for their own rule after a sign-out.

    Returns:
        The folders of each account, by the engine's id.
    """
    try:
        return json.loads((Path(settings.local_state_dir) / _OFF_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("The projects where an account is off cannot be read: %s", type(error).__name__)
        return {}


def _write_off(engine_id: str, folders: list[str]) -> None:
    """Store the projects of one account that wait for their own rule.

    Args:
        engine_id: The engine's id of the account.
        folders: The projects. None drops the account.
    """
    path = Path(settings.local_state_dir) / _OFF_FILE
    draft = path.with_name(f".{_OFF_FILE}.{uuid4().hex}")
    entries = {name: kept for name, kept in {**_read_off(), engine_id: folders}.items() if kept}
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        draft.write_text(json.dumps(entries), encoding="utf-8")
        replace_file(draft, path)
    except OSError as error:
        logger.warning("The projects where an account is off cannot be stored: %s", type(error).__name__)
    finally:
        draft.unlink(missing_ok=True)


async def _switch_back(client: T3Client, engine_id: str, folders: list[str]) -> None:
    """Give projects their own rule for an account back. The next sync tries again what fails.

    Args:
        client: The client of the engine.
        engine_id: The engine's id of the account.
        folders: The projects.
    """
    left = []
    for folder in folders:
        try:
            await _switch_in_project(client, folder, engine_id, on=True)
        except T3EngineError as error:
            logger.warning("The account %s stays off in a project: %s", engine_id, error.code)
            # The engine gives the same answer to the same wrong change.
            if not isinstance(error, (T3InvalidError, T3NotFoundError)):
                left.append(folder)
    _write_off(engine_id, left)


@contextlib.asynccontextmanager
async def held_off(provider_id: str, account_id: str = FIRST) -> AsyncGenerator[None]:
    """Keep an account off in the engine during its sign-out. The engine then ends the CLIs that hold the login.

    T3 closes the sessions of an account that is turned off. A CLI that still runs could write its login again.
    No sync runs in the meantime, because it would turn the account on.

    Args:
        provider_id: The provider.
        account_id: The account.

    Yields:
        Nothing.
    """
    if provider_id not in _DRIVERS and not provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
        # The engine never runs this CLI.
        yield
        return
    async with _lock:
        engine_id = engine_account(provider_id, account_id)
        client, spec = _Saved.client, _Saved.specs.get(engine_id)
        if client is None or spec is None:
            yield
            return
        # When a save fails, the next sync finds no saved settings and saves the account again.
        del _Saved.specs[engine_id]
        projects: list[str] = []
        try:
            try:
                await client.call("providers", "save", {**spec, "enabled": False})
                own = await _own_projects(client, engine_id)
                projects = sorted({*_read_off().get(engine_id, []), *own})
                if projects:
                    # Before the change, because the app can end during the sign-out.
                    _write_off(engine_id, projects)
                for folder in own:
                    await _switch_in_project(client, folder, engine_id, on=False)
            except T3EngineError as error:
                logger.warning("The chat engine did not stop %s for its sign-out: %s", engine_id, error.code)
            yield
        finally:
            with contextlib.suppress(T3EngineError):
                await client.call("providers", "save", spec)
                _Saved.specs[engine_id] = spec
            if projects:
                await _switch_back(client, engine_id, projects)


async def sync(client: T3Client) -> list[EngineAccount]:
    """Make the engine's accounts the same as Skynet's.

    It saves only what changed since the last sync of this client, so a call before each account action is cheap.

    Args:
        client: The client of the engine that runs now.

    Returns:
        Every account that the engine has. An account whose settings the engine refused is not in it.
        The engine's own Cursor account is the last one.

    Raises:
        AccountError: When Skynet's account list is damaged. The engine's accounts then stay as they are.
        T3EngineError: When the engine does not answer.
    """
    async with _lock:
        if _Saved.client is not client:
            _Saved.client, _Saved.specs, _Saved.order, _Saved.folders = client, {}, [], {}
        wanted, unknown = await asyncio.to_thread(_specs, await registry.provider_list())
        kept = []
        for account, spec in wanted:
            if _Saved.specs.get(account.engine_id) != spec:
                try:
                    await client.call("providers", "save", spec)
                except T3InvalidError as error:
                    # One bad setting must not stop the other accounts.
                    logger.warning("The chat engine refused the settings of %s: %s", account.engine_id, error.code)
                    continue
                _Saved.specs[account.engine_id] = spec
            kept.append(account)
        names = {account.engine_id for account, _spec_ in wanted}
        for row in await client.call("providers", "list"):
            if row["account"] in names | unknown or not _is_ours(row["account"]):
                continue
            with contextlib.suppress(T3NotFoundError):
                await client.call("providers", "remove", row["account"])
            _Saved.specs.pop(row["account"], None)
        for engine_id, folders in _read_off().items():
            if engine_id in unknown:
                # The engine can still have the account, and the next sync can find its folder.
                continue
            await _switch_back(client, engine_id, folders if engine_id in names else [])
        order = [account.engine_id for account in kept]
        if order != _Saved.order:
            # At a limit the engine moves a chat to the next account of this order.
            await client.call("providers", "setOrder", order)
            _Saved.order = order
        return [*kept, EngineAccount(CURSOR, FIRST, CURSOR)]


async def read_row(client: T3Client, provider_id: str, account_id: str = FIRST) -> dict[str, Any] | None:
    """Read what the engine says now about an account, where the engine runs.

    Args:
        client: The client of the engine.
        provider_id: The provider.
        account_id: The account.

    Returns:
        The engine's row of the account, or ``None`` when the engine does not have it.

    Raises:
        AccountError: What :func:`sync` raises.
        T3EngineError: When the engine does not answer.
    """
    try:
        engine_id = engine_account(provider_id, account_id)
    except ValueError:
        return None
    await sync(client)
    with contextlib.suppress(T3NotFoundError):
        await client.call("providers", "refresh", engine_id)
    return next((row for row in await client.call("providers", "list") if row["account"] == engine_id), None)


async def signed_in(client: T3Client, provider_id: str, account_id: str) -> bool | None:
    """Ask the engine whether an account is signed in, where the engine runs.

    Args:
        client: The client of the engine.
        provider_id: The provider.
        account_id: The account.

    Returns:
        Whether it is signed in, or ``None`` when the engine does not know.

    Raises:
        AccountError: What :func:`sync` raises, or ``removed``.
        T3EngineError: When the engine does not answer.
    """
    cli_accounts.find(provider_id, account_id)
    row = await read_row(client, provider_id, account_id)
    answer = {"signed_in": True, "signed_out": False}.get(row["signIn"]) if row else None
    email = row["email"] if row and answer else None
    if email or answer is False:
        cli_accounts.keep_email(provider_id, account_id, email or "")
    return answer


async def sign_out(client: T3Client, provider_id: str, account_id: str) -> None:
    """Sign an added account out with the engine, where the engine runs.

    Args:
        client: The client of the engine.
        provider_id: The provider.
        account_id: The added account.

    Raises:
        AccountError: ``first_account``, ``removed``, or ``logout_failed`` when the engine does not say that the
            account is signed out.
    """
    account = cli_accounts.find(provider_id, account_id)
    if account_id == FIRST:
        raise cli_accounts.AccountError("first_account", account.label)
    # This ends the CLIs of its chats. The engine runs no sign-out for an account that is off.
    async with held_off(provider_id, account_id):
        pass
    try:
        await client.call("providers", "signOut", engine_account(provider_id, account_id))
        gone = await signed_in(client, provider_id, account_id) is False
    except T3EngineError as error:
        logger.warning("The chat engine did not sign %s out: %s", provider_id, error.code)
        gone = False
    finally:
        cli_accounts.login_changed(provider_id, account_id)
    if not gone:
        raise cli_accounts.AccountError("logout_failed", account.label)
