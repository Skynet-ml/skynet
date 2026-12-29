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
import json
import logging
import os
import shutil
import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.api.model_catalog import REASONING_EFFORTS
from core.config import settings
from core.local import cli_settings
from core.local.chat_providers import acp_registry, antigravity_sign_in, provider_choices
from core.local.chat_providers.base import ProviderFactory, ProviderModel, SignedOutModels
from core.local.claude_code import search_path
from core.local.cli_accounts import FIRST, AccountError, accounts, choose, listing_env, login_change_listeners
from core.safe_paths import replace_file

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
_BY_SIGN_IN = frozenset({"pi", "opencode", "fx"})
# The CLIs whose models depend on the account. Claude Code has the same models for each account.
BY_ACCOUNT = _BY_SIGN_IN | {_CODEX}
# A listing starts ``agy acp``, which opens a browser sign-in when it is signed out. So only a user action
# starts it, and until then the menu has this one row, which runs the CLI's own default model.
_ANTIGRAVITY_DEFAULT = ProviderModel("default", "Default")
# The last rows of each account of the CLIs in ``BY_ACCOUNT``, by provider id and account id.
_account_rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
# What the last listing that answered said, by provider id, for a CLI outside ``BY_ACCOUNT``.
# :func:`known_clis` reads it and starts nothing.
_last_models: dict[str, list[ProviderModel]] = {}
_installed: dict[str, bool] = {}
# The provider and the account of each sign-in that its CLI said is missing.
_signed_out: set[tuple[str, str]] = set()
# The provider and the account (only for ``BY_ACCOUNT``) of each list that answered since the start of the process, and
# the lists that run now.
_answered: set[tuple[str, str]] = set()
_listing: Counter[str] = Counter()
# The rows of the last lists by provider and account, for the time after a restart. Only a new list knows if they are
# still true, so nothing but :func:`known_clis` reads them.
KEPT_FILE = "known-models.json"
_kept_lock = threading.Lock()
_ROW_TEXTS = ("value", "label", "provider_label")
_ROW_LISTS = ("reasoning_efforts", "capabilities", "modes")


@dataclass(frozen=True)
class KnownCli:
    """What this process knows of a provider without a start of its CLI."""

    id: str
    name: str
    installed: bool
    enabled: bool
    # As in :func:`host_cli_listing`.
    rows: tuple[dict[str, Any], ...]
    # Whether the running turn can take a text. No CLI here ends its running tool for that. A CLI that compacts can
    # refuse the text, and the message then waits for the next turn.
    steers: bool
    # Whether the rows come from a list of this process, and whether one runs now.
    is_listed: bool
    is_listing: bool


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


def _known_antigravity() -> list[ProviderModel]:
    """Return the Antigravity models that this process knows, and start nothing.

    Returns:
        The default row, then the models of the last listing that answered; signed out when it said so.
    """
    known = antigravity_sign_in.SIGN_IN.models
    rows = [_ANTIGRAVITY_DEFAULT, *(model for model in known if model.id != _ANTIGRAVITY_DEFAULT.id)]
    return SignedOutModels(rows) if isinstance(known, SignedOutModels) else rows


async def _list_antigravity(provider: ProviderFactory, user_asked: bool) -> list[ProviderModel]:
    """Return the Antigravity models that this process knows, and list them again only for the user.

    Args:
        provider: The Antigravity provider.
        user_asked: Whether a user action needs Antigravity, so its CLI may start.

    Returns:
        The rows of :func:`_known_antigravity`.
    """
    if user_asked:
        # No list limit: the user can be in the middle of the sign-in, and can stop it.
        await antigravity_sign_in.SIGN_IN.list_models(provider.list_models)
    return _known_antigravity()


def _available(provider: ProviderFactory) -> bool:
    """Look for a provider's CLI, and keep the answer for :func:`known_clis`.

    Args:
        provider: The provider.

    Returns:
        Whether it is installed.
    """
    found = _installed[provider.provider_id] = provider.available()
    return found


def _menu_rows(
    provider: ProviderFactory, label: str | None, models: list[ProviderModel], folder: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Write a provider's models as menu rows.

    Args:
        provider: The provider.
        label: The user's name for the provider, or ``None`` for its own name.
        models: The models.
        folder: The folder variable of the account; empty for the first account.

    Returns:
        ``{value, label, provider, provider_label, reasoning_efforts, capabilities, modes}`` rows;
        ``capabilities`` is the model's sorted feature list and ``modes`` its chat modes, so the
        UI hides the rest.
    """
    capabilities = sorted(account_capabilities(provider, folder))
    return [
        {
            "value": f"{provider.provider_id}/{model.id}",
            "label": model.label,
            "provider": provider.provider_id,
            "provider_label": label or provider.label,
            # A CLI can name a level that no request accepts, as Codex's `persistent`.
            "reasoning_efforts": [level for level in model.efforts if level in REASONING_EFFORTS],
            "capabilities": [name for name in capabilities if model.fast or name != "fast_mode"],
            "modes": [mode.value for mode in model.modes],
        }
        for model in models
    ]


async def _rows(
    provider: ProviderFactory, label: str | None = None, account: str | None = None, user_asked: bool = False
) -> tuple[list[dict[str, Any]], bool]:
    """List one provider's models as menu rows, or none when its CLI is missing or fails.

    Args:
        provider: The provider.
        label: The user's name for the provider, or ``None`` for its own name.
        account: The provider's account to list for, or ``None`` for the default.
        user_asked: Whether a user action needs this provider.

    Returns:
        The rows of :func:`_menu_rows`. Then whether the CLI said that nobody is signed in to it.
    """
    _listing[provider.provider_id] += 1
    try:
        if not await asyncio.to_thread(_available, provider):
            return [], False
        # The Codex list depends on the account's plan, and the lists in ``_BY_SIGN_IN`` on its sign-ins. The Claude
        # list is the same for each account, but not whether someone is signed in to it.
        by_account = getattr(provider, "list_account_models", None)
        is_claude = provider.provider_id == "claude-code"
        folder = await asyncio.to_thread(_claude_folder, account) if is_claude else {}
        if provider.provider_id in _BY_SIGN_IN:
            account = await asyncio.to_thread(_account_key, provider.provider_id, account)
        asked = folder if is_claude else account
        if provider.provider_id == _ANTIGRAVITY:
            models = await _list_antigravity(provider, user_asked)
        else:
            listing = by_account(asked) if asked and by_account else provider.list_models()
            limit = getattr(provider, "list_models_seconds", _LIST_TIMEOUT_SECONDS)
            models = await asyncio.wait_for(listing, limit)
    except Exception:
        logger.warning("The %s model list failed", provider.provider_id, exc_info=True)
        return [], False
    finally:
        _listing[provider.provider_id] -= 1
    out = isinstance(models, SignedOutModels)
    # An empty answer can be a failure, which must not lose what is known.
    if models or out:
        key = provider.provider_id, await asyncio.to_thread(_account_key, provider.provider_id, account)
        (_signed_out.add if out else _signed_out.discard)(key)
        if provider.provider_id not in BY_ACCOUNT | {_ANTIGRAVITY}:
            _last_models[provider.provider_id] = models
        _answered.add(key if provider.provider_id in BY_ACCOUNT else (provider.provider_id, ""))
    rows = await asyncio.to_thread(_menu_rows, provider, label, models, folder)
    if (models or out) and provider.provider_id != _ANTIGRAVITY:
        kept = rows
        if is_claude and account:
            # The next start shows the default account, whose folder can allow more or less.
            default = await asyncio.to_thread(_claude_folder, None)
            kept = await asyncio.to_thread(_menu_rows, provider, label, models, default)
        await asyncio.to_thread(_keep_rows, provider.provider_id, account, kept)
    return rows, out


async def _refresh() -> None:
    """Add the registry agents of a fresh index to ``PROVIDERS``."""
    for provider in await acp_registry.refresh_providers():
        PROVIDERS.setdefault(provider.provider_id, provider)


def _account_key(provider_id: str, account: str | None) -> str:
    """Name the account that a listing is about.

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
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """List the models of every provider the composer shows, grouped by provider in registry order.

    Args:
        codex_account: The Codex account of the chat whose menu asks, or ``None`` for the default.
        claude_account: The chat's Claude Code account, or ``None`` for the default.
        provider_id: The only provider to list, or ``None`` for all.
        user_asked: Whether a user action needs the providers. Only then may Antigravity start.
        accounts: The account of each other CLI by provider id. A CLI without one gets its default.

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
        *(_rows(provider, label, asked.get(provider.provider_id), user_asked) for provider, label in shown)
    )
    for (provider, _), (rows, out) in zip(shown, groups, strict=True):
        account = keys.get(provider.provider_id)
        # An empty answer can be a failure, which must not lose the models.
        if account and (rows or out or (provider.provider_id, account) not in _account_rows):
            _account_rows[provider.provider_id, account] = rows
    signed_out = [
        {"provider": provider.provider_id, "provider_label": label or provider.label}
        for (provider, label), (_, out) in zip(shown, groups, strict=True)
        if out
    ]
    return [row for rows, _ in groups for row in rows], signed_out


def runnable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Leave out Antigravity without proof of its sign-in, so no agent opens that sign-in.

    Args:
        rows: Rows of :func:`host_cli_listing`.

    Returns:
        The rows that an agent may use.
    """
    if antigravity_sign_in.SIGN_IN.proven:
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
    return runnable(kept)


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
            return rows
    rows, _ = await host_cli_listing(accounts.get(_CODEX), provider_id=provider_id, accounts=accounts)
    return runnable(rows)


async def host_cli_models(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """List the model rows of :func:`host_cli_listing` that a subagent can run.

    Args:
        accounts: The chat's account of each CLI in ``BY_ACCOUNT``. A CLI without one gets its default.

    Returns:
        The rows.
    """
    accounts = accounts or {}
    rows, _ = await host_cli_listing(accounts.get(_CODEX), accounts=accounts)
    return runnable(rows)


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
        installed = provider.installed_any_version() or cli_settings.own_program(provider.provider_id) is not None
    else:
        registry_agent, agent, installed = False, None, _available(provider)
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


def _waits_in_search(provider: ProviderFactory, choice: provider_choices.ProviderChoice | None) -> bool:
    """Tell whether a provider is a registry agent that the user removed, or never added nor installed.

    Args:
        provider: The provider.
        choice: The user's saved choice, or ``None``.

    Returns:
        Whether only the search shows it.
    """
    return isinstance(provider, acp_registry.RegistryProviderFactory) and (
        choice.removed if choice else not provider.installed_any_version()
    )


def _known_installed(provider: ProviderFactory) -> bool:
    """Tell whether a provider is installed, without the login shell that ``available`` can start.

    Args:
        provider: The provider.

    Returns:
        Also true when an earlier look found it.
    """
    if cli_settings.own_program(provider.provider_id) is not None:
        return True
    if isinstance(provider, acp_registry.RegistryProviderFactory):
        return provider.installed_any_version()
    return _installed.get(provider.provider_id, False) or shutil.which(provider.binary, path=search_path()) is not None


def _kept_path() -> Path | None:
    """Return the file with the rows of the last lists.

    Returns:
        The file, or ``None`` outside the desktop app.
    """
    return Path(settings.local_state_dir) / "chat-providers" / KEPT_FILE if settings.local_state_dir else None


def _kept_rows() -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Read the rows of the last lists.

    Returns:
        The rows by provider and account. A missing or damaged file, and a row of another form, count as none.
    """
    path = _kept_path()
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {
        provider_id: {
            account: [row for row in rows if _is_row(provider_id, row)]
            for account, rows in by_account.items()
            if isinstance(rows, list)
        }
        for provider_id, by_account in saved.items()
        if isinstance(by_account, dict)
    }


def _is_row(provider_id: str, row: Any) -> bool:
    """Tell whether a saved value is a menu row of a provider.

    Args:
        provider_id: The provider.
        row: The value.

    Returns:
        Whether each field has its type.
    """
    return (
        isinstance(row, dict)
        and all(isinstance(row.get(name), str) for name in _ROW_TEXTS)
        and row.get("provider") == provider_id
        and row["value"].startswith(f"{provider_id}/")
        and all(
            isinstance(row.get(name), list) and all(isinstance(item, str) for item in row[name]) for name in _ROW_LISTS
        )
    )


def _keep_rows(provider_id: str, account: str | None, rows: list[dict[str, Any]]) -> None:
    """Save the rows of a list that answered. A failure costs only the lists after the next restart.

    Args:
        provider_id: The provider.
        account: The account asked for, or ``None`` for the default.
        rows: Its rows.
    """
    path = _kept_path()
    if path is None:
        return
    key = _account_key(provider_id, account) if provider_id in BY_ACCOUNT else ""
    with _kept_lock:
        saved = _kept_rows()
        if saved.get(provider_id, {}).get(key) == rows:
            return
        saved.setdefault(provider_id, {})[key] = rows
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(saved), encoding="utf-8")
            replace_file(tmp, path)
        except OSError as error:
            logger.warning("The model lists for the next start were not saved (%s)", type(error).__name__)


def _usable(provider_id: str) -> list[str]:
    """List the accounts of a CLI that a new chat can use.

    Args:
        provider_id: The CLI.

    Returns:
        Their ids, the default account first.
    """
    try:
        return [
            account.id
            for account in sorted(accounts(provider_id), key=lambda one: not one.default)
            if not account.paused
        ]
    except AccountError:
        return [FIRST]


def _known_account_rows(provider_id: str, kept: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Collect the models of each account that a new chat can use, for a CLI in ``BY_ACCOUNT``.

    Args:
        provider_id: The CLI.
        kept: The saved rows by account, for an account with no list in this process.

    Returns:
        The rows of the default account, then the other models of the other accounts.
    """
    rows: dict[str, dict[str, Any]] = {}
    for account in _usable(provider_id):
        for row in _account_rows.get((provider_id, account)) or kept.get(account, []):
            rows.setdefault(row["value"], row)
    return list(rows.values())


def account_lacks_model(provider_id: str, account_id: str, value: str) -> bool:
    """Tell whether the last list of an account shows that it does not have a model.

    Args:
        provider_id: The provider. Only the models of a CLI in ``BY_ACCOUNT`` depend on the account.
        account_id: The account.
        value: The model as in the menu.

    Returns:
        False also when nobody listed the account, or its list failed: then the CLI itself decides.
    """
    rows = _account_rows.get((provider_id, account_id)) if provider_id in BY_ACCOUNT else None
    return bool(rows) and all(row["value"] != value for row in rows or [])


def _is_listed(provider_id: str) -> bool:
    """Tell whether each list of a provider answered in this process.

    Args:
        provider_id: The provider.

    Returns:
        For a CLI in ``BY_ACCOUNT``, only when each account that a new chat can use has its list.
    """
    if provider_id == _ANTIGRAVITY:
        # Only a person starts this list, and the default row always runs.
        return True
    keys = _usable(provider_id) if provider_id in BY_ACCOUNT else [""]
    return all((provider_id, key) in _answered for key in keys)


def known_clis() -> list[KnownCli]:
    """List the providers of :func:`provider_list` with the models of their last listing, for a paired phone.

    It starts no process, reads no network and opens no sign-in, so a CLI that no listing asked yet has the
    models of the last process. It reads files, so run it off the event loop.

    Returns:
        The providers, in registry order.
    """
    choices, kept = provider_choices.load(_choices_path()), _kept_rows()
    found = []
    for provider in list(PROVIDERS.values()):
        choice = choices.get(provider.provider_id)
        if _waits_in_search(provider, choice):
            continue
        label = choice.label if choice else None
        installed = _known_installed(provider)
        if not installed:
            rows = []
        elif provider.provider_id in BY_ACCOUNT:
            rows = _known_account_rows(provider.provider_id, kept.get(provider.provider_id, {}))
        elif provider.provider_id == _ANTIGRAVITY:
            rows = _menu_rows(provider, label, _known_antigravity(), {})
        elif provider.provider_id not in _last_models:
            rows = kept.get(provider.provider_id, {}).get("", [])
        else:
            folder = _claude_folder(None) if provider.provider_id == "claude-code" else {}
            rows = _menu_rows(provider, label, _last_models.get(provider.provider_id, []), folder)
        found.append(
            KnownCli(
                id=provider.provider_id,
                name=label or provider.label,
                installed=installed,
                enabled=_shows(provider, choice),
                rows=tuple(rows),
                steers="steer" in provider.capabilities,
                is_listed=_is_listed(provider.provider_id),
                is_listing=_listing[provider.provider_id] > 0,
            )
        )
    return found


def known_sign_in(provider_id: str, account_id: str) -> bool | None:
    """Tell what the CLI itself said last about a sign-in, and start nothing.

    Args:
        provider_id: The provider.
        account_id: The account; :data:`FIRST` for a CLI with one account only.

    Returns:
        ``False`` when the CLI said that nobody is signed in, ``True`` for a proven Antigravity sign-in, else ``None``.
    """
    if provider_id == _ANTIGRAVITY:
        sign_in = antigravity_sign_in.SIGN_IN
        return sign_in.proven or (False if isinstance(sign_in.models, SignedOutModels) else None)
    return False if (provider_id, account_id) in _signed_out else None


def _forget_sign_in(provider_id: str, account_id: str) -> None:
    """Drop the last answer about an account whose sign-in changes now.

    Args:
        provider_id: The provider.
        account_id: The account.
    """
    _signed_out.discard((provider_id, account_id))


login_change_listeners.append(_forget_sign_in)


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
            if _waits_in_search(provider, choice):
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


async def remove_provider(provider_id: str) -> None:
    """Remove one provider: a built-in CLI goes back to its default, a registry agent goes away.

    A registry agent keeps a removed mark, because an installed one shows without a choice. A
    registry id that the index no longer lists only loses its saved choice.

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
    if isinstance(PROVIDERS.get(provider_id), acp_registry.RegistryProviderFactory):
        choice = provider_choices.ProviderChoice(enabled=False, removed=True)
        await asyncio.to_thread(provider_choices.save_choice, path, provider_id, choice)
    else:
        await asyncio.to_thread(provider_choices.remove_choice, path, provider_id)
