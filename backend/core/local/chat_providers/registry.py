"""Find the host CLI chat providers and parse ``<provider_id>/<model>`` composer picks.

Each adapter module in this package exports ``PROVIDER`` (a ``ProviderFactory``).
A module that does not exist, or exports no ``PROVIDER``, adds no provider, so
one missing adapter never breaks the chat. ``acp_registry`` adds one
``acp:<id>`` provider per public ACP registry agent; a dedicated adapter's id
never collides with these.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

from core.api.model_catalog import CLI_EFFORTS
from core.config import settings
from core.local import cli_model_rows, cli_session, cli_settings
from core.local.chat_providers import acp_registry, antigravity_sign_in, kept_clis, provider_choices
from core.local.chat_providers.base import ProviderFactory, ProviderModel, SignedOutModels
from core.local.cli_accounts import DROID, FIRST, AccountError, check_env_secrets, choose, listing_env

logger = logging.getLogger(__name__)

_MODULES = (
    "claude",
    "codex",
    "acp",
    "antigravity",
    "kiro",
    "copilot",
    "opencode",
    "pi",
    "muse",
    "fx",
)
# A CLI that hangs on its model list must not hold the model menu.
_LIST_TIMEOUT_SECONDS = 20.0
_CODEX = "codex-cli"
_ANTIGRAVITY = "antigravity"
# Their model lists hold only what the account's own sign-ins give.
_BY_SIGN_IN = frozenset({"pi", "opencode", "fx", DROID})
# The CLIs whose models depend on the account. Claude Code has the same models for each account.
BY_ACCOUNT = _BY_SIGN_IN | {_CODEX, _ANTIGRAVITY}
# The CLIs whose own config in the chat's folder can add models.
_BY_PROJECT = frozenset({"opencode"})
# A listing starts ``agy acp``, which opens a browser sign-in when it is signed out. So only a user action
# starts it, and until then the menu has this one row, which runs the CLI's own default model.
_ANTIGRAVITY_DEFAULT = ProviderModel("default", "Default")
# The last rows of each account of the CLIs in ``BY_ACCOUNT``, by provider id and account id.
_account_rows: dict[tuple[str, str], list[dict[str, Any]]] = {}


def _load() -> dict[str, ProviderFactory]:
    """Import every adapter module and collect its ``PROVIDER``.

    Returns:
        The providers by ``provider_id``, in ``_MODULES`` order.
    """
    found: dict[str, ProviderFactory] = {}
    for name in _MODULES:
        module_name = f"{__package__}.{name}"
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            if error.name != module_name:
                raise
            continue
        provider = getattr(module, "PROVIDER", None)
        if provider is not None:
            found[provider.provider_id] = provider
    for provider in acp_registry.providers():
        found.setdefault(provider.provider_id, provider)
    return found


PROVIDERS: dict[str, ProviderFactory] = _load()


def resolve(pick: str | None) -> tuple[ProviderFactory, str] | None:
    """Split a composer pick into its provider and the provider-local model id.

    Args:
        pick: The composer's model pick, ``<provider_id>/<model>``.

    Returns:
        The provider and the model id, or ``None`` when no registered provider has the prefix.
    """
    prefix, _, model = str(pick or "").strip().partition("/")
    provider = PROVIDERS.get(prefix)
    if provider is None or not model:
        return None
    return provider, model


def is_host_cli_model(pick: str | None) -> bool:
    """Tell whether a composer pick names a model on a host CLI provider.

    Args:
        pick: The composer's model pick.

    Returns:
        Whether a registered provider runs the pick.
    """
    return resolve(pick) is not None


def _choices_path() -> Path | None:
    """Return the Mac app's provider choices file.

    Returns:
        The file, or ``None`` outside the Mac app.
    """
    return provider_choices.choices_path(settings.local_state_dir) if settings.local_state_dir else None


def _shows(provider: ProviderFactory, choice: provider_choices.ProviderChoice | None) -> bool:
    """Tell whether the composer lists a provider, by T3's rule.

    Args:
        provider: The provider.
        choice: The user's saved choice, or ``None``.

    Returns:
        Whether it shows; a built-in CLI still needs its binary to list rows.
    """
    if isinstance(provider, acp_registry.RegistryProviderFactory):
        return provider_choices.shows(choice, registry_agent=True, installed=provider.installed_any_version())
    return provider_choices.shows(choice, registry_agent=False, installed=True)


def turned_on(provider: ProviderFactory) -> bool:
    """Tell whether the user has a provider turned on, so that a list may start its CLI.

    Args:
        provider: The provider.

    Returns:
        Whether the composer lists it.
    """
    return _shows(provider, provider_choices.load(_choices_path()).get(provider.provider_id))


def starts_without_install(provider_id: str) -> bool:
    """Tell whether a registry agent is on and can start as it is now.

    An older installed version does not count, because the next start would install the new one.

    Args:
        provider_id: The agent's provider id, which can come from a request.

    Returns:
        Whether the user turned it on, and Skynet installed its current version or the user set its program.
    """
    provider = PROVIDERS.get(provider_id)
    return (
        isinstance(provider, acp_registry.RegistryProviderFactory)
        and turned_on(provider)
        and (provider.installed() or cli_settings.own_program(provider_id) is not None)
    )


def _claude_folder(account: str | None) -> dict[str, str]:
    """Return the folder variable of the Claude Code account whose sign-in the listing reports.

    Args:
        account: The chat's account, or ``None`` for the default.

    Returns:
        One variable, or nothing for the first account and when no account can be used: the models
        are the same for each account, so the menu keeps them.
    """
    try:
        return listing_env("claude-code", account)
    except AccountError:
        return {}


def account_capabilities(provider: ProviderFactory, folder: Mapping[str, str]) -> frozenset[str]:
    """Return a provider's features for one account, because Claude Code reads its settings from the account's folder.

    Args:
        provider: The provider.
        folder: The folder variable of the account; empty for the first account.

    Returns:
        The features.
    """
    by_account = getattr(provider, "account_capabilities", None)
    return by_account(folder) if by_account else provider.capabilities


def _antigravity_folder(account: str | None) -> str:
    """Return the folder of the Antigravity account that a menu lists for.

    Args:
        account: The chat's account, or ``None`` for the default.

    Returns:
        The added account's folder, or ``""`` for the first account and when no account can be used.
    """
    try:
        return kept_clis.account_folder(_ANTIGRAVITY, listing_env(_ANTIGRAVITY, account))
    except AccountError:
        return ""


async def _list_antigravity(provider: ProviderFactory, user_asked: bool, account: str | None) -> list[ProviderModel]:
    """Return the Antigravity models that this process knows, and list them again only for the user.

    Args:
        provider: The Antigravity provider.
        user_asked: Whether a user action needs Antigravity, so its CLI may start.
        account: The chat's account, or ``None`` for the default.

    Returns:
        The default row, then the models of the last listing that answered; signed out when it said so.
    """
    folder = await asyncio.to_thread(_antigravity_folder, account)
    sign_in = antigravity_sign_in.sign_in(folder)
    by_account = getattr(provider, "list_account_models", None)
    if user_asked:
        # No list limit: the user can be in the middle of the sign-in, and can stop it.
        await sign_in.list_models(partial(by_account, account) if folder and by_account else provider.list_models)
    known = sign_in.models
    rows = [_ANTIGRAVITY_DEFAULT, *(model for model in known if model.id != _ANTIGRAVITY_DEFAULT.id)]
    return SignedOutModels(rows) if isinstance(known, SignedOutModels) else rows


async def antigravity_failed(account: str | None) -> bool:
    """Tell whether the last Antigravity listing that the user asked for gave no answer.

    Args:
        account: The chat's account, or ``None`` for the default.

    Returns:
        Whether it failed.
    """
    return antigravity_sign_in.sign_in(await asyncio.to_thread(_antigravity_folder, account)).failed


async def _rows(
    provider: ProviderFactory,
    label: str | None = None,
    account: str | None = None,
    user_asked: bool = False,
    project: Path | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """List one provider's models as menu rows, or none when its CLI is missing or fails.

    Args:
        provider: The provider.
        label: The user's name for the provider, or ``None`` for its own name.
        account: The provider's account to list for, or ``None`` for the default.
        user_asked: Whether a user action needs this provider.
        project: The chat's folder, for a provider in ``_BY_PROJECT``.

    Returns:
        ``{value, label, provider, provider_label, reasoning_efforts, capabilities, modes}`` rows;
        ``capabilities`` is the model's sorted feature list and ``modes`` its chat modes, so the
        UI hides the rest. Then whether the CLI said that nobody is signed in to it.
    """
    try:
        if not await asyncio.to_thread(provider.available):
            return [], False
        await asyncio.to_thread(check_env_secrets, provider.provider_id)
        # T3 Code's rule: a signed-out Kiro can open a browser sign-in when it lists its models.
        if provider.provider_id == "kiro" and await asyncio.to_thread(cli_session.chat_sign_in, "kiro") is False:
            return [], True
        # The Codex list depends on the account's plan, and the lists in ``_BY_SIGN_IN`` on its sign-ins. The Claude
        # list is the same for each account, but not whether someone is signed in to it.
        by_account = getattr(provider, "list_account_models", None)
        is_claude = provider.provider_id == "claude-code"
        folder = await asyncio.to_thread(_claude_folder, account) if is_claude else {}
        if provider.provider_id in _BY_SIGN_IN:
            account = await asyncio.to_thread(_account_key, provider.provider_id, account)
        asked = folder if is_claude else account
        if provider.provider_id == _ANTIGRAVITY:
            models = await _list_antigravity(provider, user_asked, account)
        else:
            if project and by_account:
                listing = by_account(asked, project)
            else:
                listing = by_account(asked) if asked and by_account else provider.list_models()
            limit = getattr(provider, "list_models_seconds", _LIST_TIMEOUT_SECONDS)
            models = await asyncio.wait_for(listing, limit)
    except Exception:
        logger.warning("The %s model list failed", provider.provider_id, exc_info=True)
        return [], False
    capabilities = sorted(await asyncio.to_thread(account_capabilities, provider, folder))
    rows = [
        {
            "value": f"{provider.provider_id}/{model.id}",
            "label": model.label,
            "provider": provider.provider_id,
            "provider_label": label or provider.label,
            # A CLI can name a level that no request accepts.
            "reasoning_efforts": [level for level in model.efforts if level in CLI_EFFORTS],
            "capabilities": [name for name in capabilities if model.fast or name != "fast_mode"],
            "modes": [mode.value for mode in model.modes],
            "options": [option.row() for option in model.options],
        }
        for model in models
    ]
    rows = await asyncio.to_thread(cli_model_rows.with_added_models, provider.provider_id, rows)
    return rows, isinstance(models, SignedOutModels)


async def _refresh() -> None:
    """Add the registry agents of a fresh index to ``PROVIDERS``."""
    for provider in await acp_registry.refresh_providers():
        PROVIDERS.setdefault(provider.provider_id, provider)


def _account_key(provider_id: str, account: str | None) -> str:
    """Name the account whose rows a listing gives.

    Args:
        provider_id: The provider.
        account: The account asked for, or ``None`` for the default.

    Returns:
        The account's id.
    """
    if account:
        return account
    try:
        return choose(provider_id).id
    except AccountError:
        return FIRST


async def host_cli_listing(
    codex_account: str | None = None,
    claude_account: str | None = None,
    provider_id: str | None = None,
    *,
    user_asked: bool = False,
    accounts: Mapping[str, str | None] | None = None,
    project: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """List the models of every provider the composer shows, grouped by provider in registry order.

    Args:
        codex_account: The Codex account of the chat whose menu asks, or ``None`` for the default.
        claude_account: The chat's Claude Code account, or ``None`` for the default.
        provider_id: The only provider to list, or ``None`` for all.
        user_asked: Whether a user action needs the providers. Only then may Antigravity start.
        accounts: The account of each other CLI by provider id. A CLI without one gets its default.
        project: The chat's folder, whose own config can add models. The caller checked that the user picked it.

    Returns:
        The rows of each provider in turn: installed built-in CLIs the user did not turn off, and
        the registry agents the user added (or Skynet already installed). Then the
        ``{provider, provider_label}`` of each of them that is signed out.
    """
    if provider_id is None:
        await _refresh()
    choices = await asyncio.to_thread(provider_choices.load, _choices_path())
    shown = []
    for provider in PROVIDERS.values():
        if provider_id not in (None, provider.provider_id):
            continue
        choice = choices.get(provider.provider_id)
        if await asyncio.to_thread(_shows, provider, choice):
            shown.append((provider, choice.label if choice else None))
    asked = {**(accounts or {}), _CODEX: codex_account, "claude-code": claude_account}
    keys = {
        provider.provider_id: await asyncio.to_thread(
            _account_key, provider.provider_id, asked.get(provider.provider_id)
        )
        for provider, _ in shown
        if provider.provider_id in BY_ACCOUNT
    }
    groups = await asyncio.gather(
        *(
            _rows(
                provider,
                label,
                asked.get(provider.provider_id),
                user_asked,
                project if provider.provider_id in _BY_PROJECT else None,
            )
            for provider, label in shown
        )
    )
    for (provider, _), (rows, out) in zip(shown, groups, strict=True):
        account = keys.get(provider.provider_id)
        # The kept rows serve every chat, and another chat cannot run the models of this project.
        if project and provider.provider_id in _BY_PROJECT:
            continue
        # An empty answer can be a failure, which must not lose the models.
        if account and (rows or out or (provider.provider_id, account) not in _account_rows):
            _account_rows[provider.provider_id, account] = rows
    signed_out = [
        {"provider": provider.provider_id, "provider_label": label or provider.label}
        for (provider, label), (_, out) in zip(shown, groups, strict=True)
        if out
    ]
    return [row for rows, _ in groups for row in rows], signed_out


async def runnable(rows: list[dict[str, Any]], accounts: Mapping[str, str]) -> list[dict[str, Any]]:
    """Leave out Antigravity without proof of its sign-in, so no agent opens that sign-in.

    Args:
        rows: Rows of :func:`host_cli_listing`.
        accounts: The chat's account of each CLI in ``BY_ACCOUNT``. A CLI without one gets its default.

    Returns:
        The rows that an agent may use.
    """
    folder = await asyncio.to_thread(_antigravity_folder, accounts.get(_ANTIGRAVITY))
    if await asyncio.to_thread(antigravity_sign_in.signed_in, folder):
        return rows
    return [row for row in rows if row["provider"] != _ANTIGRAVITY]


async def are_default(accounts: Mapping[str, str]) -> bool:
    """Tell whether a listing for a chat's accounts gives the same rows as one for the default accounts.

    Args:
        accounts: The chat's account of each CLI in ``BY_ACCOUNT`` that has one, by provider id.

    Returns:
        Whether each account is the default of its CLI.
    """
    for provider_id, account in accounts.items():
        if account != await asyncio.to_thread(_account_key, provider_id, None):
            return False
    return True


async def known_rows(rows: list[dict[str, Any]], accounts: Mapping[str, str]) -> list[dict[str, Any]]:
    """Keep the rows of an earlier listing that a chat can run now, and start no CLI.

    Args:
        rows: Rows of an earlier listing, which can be of other accounts.
        accounts: The chat's account of each CLI in ``BY_ACCOUNT``. A CLI without one gets its default.

    Returns:
        The rows, where each CLI in ``BY_ACCOUNT`` has only the rows that are known for the chat's account.
    """
    kept: list[dict[str, Any]] = []
    for provider_id in dict.fromkeys(row["provider"] for row in rows):
        if provider_id in BY_ACCOUNT:
            account = await asyncio.to_thread(_account_key, provider_id, accounts.get(provider_id))
            kept.extend(_account_rows.get((provider_id, account), []))
        else:
            kept.extend(row for row in rows if row["provider"] == provider_id)
    return await runnable(kept, accounts)


async def tagged_rows(provider_id: str, accounts: Mapping[str, str]) -> list[dict[str, Any]]:
    """Return one provider's rows for a tagged model that the last full listing missed.

    Args:
        provider_id: The provider.
        accounts: The chat's account of each CLI in ``BY_ACCOUNT``. A CLI without one gets its default.

    Returns:
        The rows that this process has; a CLI in ``BY_ACCOUNT`` lists itself once for an account with none.
    """
    if provider_id in BY_ACCOUNT:
        account = await asyncio.to_thread(_account_key, provider_id, accounts.get(provider_id))
        rows = _account_rows.get((provider_id, account))
        if rows is not None:
            return await runnable(rows, accounts)
    rows, _ = await host_cli_listing(accounts.get(_CODEX), provider_id=provider_id, accounts=accounts)
    return await runnable(rows, accounts)


async def host_cli_models(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """List the model rows of :func:`host_cli_listing` that a subagent can run.

    Args:
        accounts: The chat's account of each CLI in ``BY_ACCOUNT``. A CLI without one gets its default.

    Returns:
        The rows.
    """
    accounts = accounts or {}
    rows, _ = await host_cli_listing(accounts.get(_CODEX), accounts=accounts)
    return await runnable(rows, accounts)


def _entry(provider: ProviderFactory, choice: provider_choices.ProviderChoice | None) -> dict[str, Any]:
    """Describe one provider for the provider list; reads only binary presence, never credentials.

    Args:
        provider: The provider.
        choice: The user's saved choice, or ``None``.

    Returns:
        ``{id, name, label, kind, binary, installed, enabled, added, login_command, install_command,
        install_url, description, own_plan}``.
    """
    if isinstance(provider, acp_registry.RegistryProviderFactory):
        # A version bump must not hide an agent Skynet installed before; its next run installs the new one.
        # The user's own program needs no install.
        registry_agent, agent = True, provider.agent()
        installed = provider.installed_any_version() or cli_settings.engine_program(provider.provider_id) is not None
    else:
        registry_agent, agent, installed = False, None, provider.available()
    return {
        "id": provider.provider_id,
        "name": provider.label,
        "label": choice.label if choice else None,
        "kind": "acp" if registry_agent else "cli",
        "binary": None if registry_agent else provider.binary,
        "installed": installed,
        "enabled": _shows(provider, choice),
        "added": choice is not None,
        "login_command": provider_choices.LOGIN_COMMANDS.get(provider.provider_id),
        "install_command": provider_choices.INSTALL_COMMANDS.get(provider.provider_id),
        "install_url": acp_registry.website(agent) or provider_choices.INSTALL_URLS.get(provider.provider_id),
        "description": (agent or {}).get("description"),
        "own_plan": provider_choices.own_plan(provider.provider_id),
    }


async def provider_list() -> list[dict[str, Any]]:
    """List the providers for the Add provider flow and the setup tour, in registry order.

    Returns:
        Every built-in CLI, installed or not, and the registry agents the user added or Skynet
        installed.
    """
    await _refresh()
    choices = await asyncio.to_thread(provider_choices.load, _choices_path())

    def build() -> list[dict[str, Any]]:
        """Read each provider's status off the event loop.

        Returns:
            The entries.
        """
        entries = []
        for provider in PROVIDERS.values():
            choice = choices.get(provider.provider_id)
            # A registry agent the user removed, or never added nor installed, waits in the search.
            if isinstance(provider, acp_registry.RegistryProviderFactory) and (
                choice.removed if choice else not provider.installed_any_version()
            ):
                continue
            entries.append(_entry(provider, choice))
        return entries

    return await asyncio.to_thread(build)


async def registry_agents(query: str = "") -> list[dict[str, Any]]:
    """Search the ACP registry agents that run on this host, as T3's registry search step does.

    Args:
        query: The search text; blank lists them all.

    Returns:
        ``{id, name, description, install_url, installed, added}`` rows, in registry order.
    """
    await _refresh()
    choices = await asyncio.to_thread(provider_choices.load, _choices_path())

    def build() -> list[dict[str, Any]]:
        """Read the index and each agent's install state off the event loop.

        The runner lookup may also start a login shell.

        Returns:
            The rows.
        """
        rows = []
        for provider in PROVIDERS.values():
            if not isinstance(provider, acp_registry.RegistryProviderFactory):
                continue
            agent = provider.agent()
            if agent is None or not provider_choices.matches(agent, query):
                continue
            if not provider_choices.own_plan(provider.provider_id):
                continue
            if not provider.available():
                continue
            choice = choices.get(provider.provider_id)
            rows.append(
                {
                    "id": provider.provider_id,
                    "name": provider.label,
                    "description": agent.get("description"),
                    "install_url": acp_registry.website(agent),
                    "installed": provider.installed(),
                    "added": choice is not None and not choice.removed,
                }
            )
        return rows

    return await asyncio.to_thread(build)


async def _known(provider_id: str) -> bool:
    """Tell whether a provider has the id, after a fresh registry index when it is not known yet.

    ``PROVIDERS`` holds only the registry agents of the index that the process saw last, so after
    a restart an added agent is unknown until the index loads again.

    Args:
        provider_id: The provider.

    Returns:
        Whether ``PROVIDERS`` has the id.
    """
    if provider_id not in PROVIDERS:
        await _refresh()
    return provider_id in PROVIDERS


async def check_provider(provider_id: str) -> None:
    """Refuse a provider that has no settings here.

    Args:
        provider_id: The provider.

    Raises:
        KeyError: When no provider has the id, or outside the Mac app.
    """
    if _choices_path() is None or not await _known(provider_id):
        raise KeyError(provider_id)


async def save_provider(provider_id: str, *, enabled: bool, label: str | None) -> None:
    """Save the user's choice for one provider.

    Args:
        provider_id: The provider.
        enabled: Whether the composer shows it.
        label: The user's name for it; blank means its own name.

    Raises:
        KeyError: When no provider has the id, or outside the Mac app.
        ValueError: When the label is too long.
    """
    path = _choices_path()
    if path is None or not await _known(provider_id):
        raise KeyError(provider_id)
    choice = provider_choices.ProviderChoice(enabled=enabled, label=provider_choices.clean_label(label))
    await asyncio.to_thread(provider_choices.save_choice, path, provider_id, choice)


async def add_local_agent(name: str, command: str, args: list[str]) -> str:
    """Add an ACP agent that the user runs with a command of their own, and show it.

    Args:
        name: The name to show.
        command: A path, or a name on the search path.
        args: The arguments, which no shell reads.

    Returns:
        The provider id.

    Raises:
        KeyError: Outside the Mac app.
        RegistryError: When the program cannot run, or a value is not valid.
    """
    catalog = acp_registry.default_catalog()
    if catalog is None:
        raise KeyError(name)
    provider_id = await asyncio.to_thread(catalog.add_local_agent, name, command, args)
    await save_provider(provider_id, enabled=True, label=None)
    return provider_id


async def remove_provider(provider_id: str) -> None:
    """Remove one provider: a built-in CLI goes back to its default, a registry agent goes away.

    A registry agent keeps a removed mark, because an installed one shows without a choice. An agent
    that the user added by its command is forgotten, because no search lists it. A registry id that
    the index no longer lists only loses its saved choice.

    Args:
        provider_id: The provider.

    Raises:
        KeyError: When no provider has the id and it is not a registry id, or outside the Mac app.
    """
    path = _choices_path()
    if path is None:
        raise KeyError(provider_id)
    known = await _known(provider_id)
    if not known and not provider_id.startswith(acp_registry.PROVIDER_ID_PREFIX):
        raise KeyError(provider_id)
    catalog = acp_registry.default_catalog()
    agent_id = provider_id.removeprefix(acp_registry.PROVIDER_ID_PREFIX)
    if catalog and agent_id != provider_id and await asyncio.to_thread(catalog.remove_local_agent, agent_id):
        PROVIDERS.pop(provider_id, None)
    if isinstance(PROVIDERS.get(provider_id), acp_registry.RegistryProviderFactory):
        choice = provider_choices.ProviderChoice(enabled=False, removed=True)
        await asyncio.to_thread(provider_choices.save_choice, path, provider_id, choice)
    else:
        await asyncio.to_thread(provider_choices.remove_choice, path, provider_id)


async def uninstall_program(provider_id: str) -> bool:
    """Delete the program of a removed registry agent. Call it after the agent's processes ended.

    Args:
        provider_id: The provider.

    Returns:
        Whether nothing that Skynet installed for the agent is left.
    """
    catalog = acp_registry.default_catalog()
    agent_id = provider_id.removeprefix(acp_registry.PROVIDER_ID_PREFIX)
    if catalog is None or agent_id == provider_id:
        return True
    try:
        await catalog.uninstall(agent_id)
    except (acp_registry.RegistryError, OSError):
        logger.warning("Skynet could not delete the program of %s", provider_id, exc_info=True)
        return False
    return True
