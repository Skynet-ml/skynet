"""Report to a paired phone what this computer can run, and check the choices of the phone (SKY-1719).

:func:`read_choices` collects what the computer knows already: it starts no CLI and opens no sign-in or window. The
caller brings the rows of the saved keys and of Skynet credit, because they come from the network. :func:`report`
writes the choices for the phone, and :func:`resolve` turns the ids that the phone sends back into real values.

The report has no key, path or email address. An id in it is a keyed hash, so another account or computer has other
ids. A label can come from the person, a CLI or a model server, so each one goes through :func:`_shown`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ...api.local_model_menu import row_sees_images
from ...api.model_catalog import CatalogModel
from ...billing.byok_vault import STATUS_INVALID, STATUS_VERIFIED, ProviderKeyVault, ProviderKeyView
from ...billing.credential_safety import REDACTED_CREDENTIAL, safe_failure_text
from ...config import settings
from ...remote_control.protocol import BRANCH, EFFORT, ID, MODEL
from ...safe_paths import open_below
from ...storage.models import AgentConversationModel
from .. import cli_accounts, cli_quota, command_sandbox
from ..chat_providers import registry
from ..chat_providers.base import ChatMode
from ..chat_providers.registry import KnownCli
from ..cli_accounts import AccountError, CliAccount
from ..clones import CLONES_FOLDER, WorkspaceError, clone_folder, existing_clone
from ..picked_folders import is_picked
from .policy import Limits

_NAME_CHARS = 256
# As many rows as the contract allows in each list.
_MAX_CLIS = 100
_MAX_MODELS = 2000
_MAX_ROWS = 200
_MAX_REPOSITORIES = 1000
_MAX_BRANCHES = 1000
_ANTIGRAVITY = "antigravity"
_LOW_PERCENT = 80
_PLATFORMS = {"darwin": "macos", "win32": "windows"}
_EMAIL = re.compile(r"[^\s@<>()]+@[^\s@]+\.[^\W\d_]{2,}")
# Between the parts of a path, also in the forms of a URL and with signs that look the same.
_SEPARATOR = re.compile(r"[\\/\u2044\u2215\u29f8\uff0f\uff3c]|%2f|%5c", re.IGNORECASE)
_LAST_PART = re.compile(r"[^\W_][\w.+:-]*")
_NAME = r"[A-Za-z0-9][A-Za-z0-9._+:-]*"
# One name, with the prefix that Skynet gives. A name with a "/" can be a path without its first sign.
_ONE_NAME = re.compile(rf"(?:{_NAME}/)?{_NAME}")
# OpenRouter's own catalog has only ``org/name``.
_CATALOG_NAME = re.compile(rf"(?:openrouter::)?openrouter/{_NAME}/{_NAME}")
# A person can paste a whole key into the name of a key, also one of a form that nobody knows.
_LONG_RUN = re.compile(r"(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,}")

# Why the computer refuses a choice, with the plain text. The phone knows exactly these codes. No text has a value from the phone or the computer.
REFUSALS = {
    "folder_not_allowed": "This folder is not approved for the phone. Approve it on your computer.",
    "repository_not_allowed": "This repository is not available to the phone. Check the limits on your computer.",
    "branch_not_found": "The computer cannot start on this branch.",
    # Also for a CLI that is off or not installed, and for an option that the model does not have.
    "model_not_found": "Your computer does not offer this model with these options now.",
    "cli_signed_out": "Sign in on your computer.",
    "account_not_found": "This account is not on your computer.",
    "account_paused": "This account is paused on your computer.",
    "key_not_working": "This saved key does not work. Check it in the settings.",
    "mode_above_limit": "This permission mode is above the limit on your computer.",
    "full_access_off": "Full access is off for the phone on your computer.",
}


class ChoiceError(Exception):
    """Refuse a choice of the phone. ``reason`` is a code of :data:`REFUSALS`, and the text of the error its text."""

    def __init__(self, reason: str) -> None:
        """Keep the code.

        Args:
            reason: The code.
        """
        super().__init__(REFUSALS[reason])
        self.reason = reason


@dataclass(frozen=True)
class Model:
    """A model that the phone can choose. ``value`` is the one that a turn takes."""

    id: str
    value: str
    label: str
    paid_by: str
    efforts: tuple[str, ...]
    default_effort: str | None
    fast: bool
    modes: tuple[str, ...]
    plan: bool
    cli_id: str | None = None
    # The opaque id of the saved key that pays. A model of a key has none when no key works.
    key_id: str | None = None
    # Whether the name comes from OpenRouter's catalog, and not from a CLI or a server of the person.
    from_catalog: bool = False
    # Whether the model reads images, or ``None`` when nobody told this computer.
    images: bool | None = None


@dataclass(frozen=True)
class Repository:
    """A repository on github.com with the branches that a chat here can start on."""

    name: str
    branches: tuple[str, ...]


@dataclass(frozen=True)
class Choices:
    """What this computer can run for one user at one moment. The keys of the maps are the ids that the phone gets."""

    computer_id: str
    limits: Limits
    clis: tuple[KnownCli, ...]
    models: Mapping[str, Model]
    accounts: Mapping[str, CliAccount]
    keys: Mapping[str, ProviderKeyView]
    folders: Mapping[str, str]
    repositories: Mapping[str, Repository]
    # ``ready``, ``loading`` or ``unknown``.
    models_state: str


@dataclass(frozen=True)
class Choice:
    """The checked real values of a ``new_chat.start`` body."""

    model: Model
    effort: str | None
    fast: bool
    plan: bool
    mode: ChatMode
    # ``None`` for a model that no CLI runs.
    account: CliAccount | None
    # The approved folder, or the place of the repository's clone.
    folder: str
    repository: str | None = None
    branch: str | None = None


def _shown(text: str | None, fallback: str, *, typed: bool = False) -> str:
    """Make a text safe for the phone.

    Args:
        text: The text.
        fallback: What the phone gets when the text is empty or holds an email address or a key.
        typed: Whether a person typed the text, so that a long run of letters and digits can be a key.

    Returns:
        One short line. Of a text with parts, as a path has them, only the last part stays, and only as one name.
    """
    text = text or ""
    if REDACTED_CREDENTIAL in safe_failure_text(text) or _EMAIL.search(text) or (typed and _LONG_RUN.search(text)):
        return fallback
    parts = _SEPARATOR.split(text)
    if len(parts) > 1:
        text = next((part for part in reversed(parts) if part.strip()), "").strip(" \t'\")]}>.,;|")
        if _LAST_PART.fullmatch(text) is None:
            return fallback
    return safe_failure_text(text)[:_NAME_CHARS].strip() or fallback


def is_harmless(value: str, *, from_catalog: bool) -> bool:
    """Tell whether the phone may see the real value of a model.

    Args:
        value: The value.
        from_catalog: Whether it comes from OpenRouter's catalog.

    Returns:
        True only for one name after the prefix of Skynet, or for a name of OpenRouter's catalog.
    """
    known = _ONE_NAME.fullmatch(value) or (from_catalog and _CATALOG_NAME.fullmatch(value))
    return bool(known) and _is(value, MODEL) and _shown(value.rpartition("/")[2], "") != ""


def _is(value: str | None, schema: Mapping[str, Any]) -> bool:
    """Tell whether a text has the form that the contract asks for.

    Args:
        value: The text.
        schema: A schema with a pattern.

    Returns:
        True when the contract takes it.
    """
    return value is not None and re.fullmatch(schema["pattern"], value) is not None


def _opaque(secret: bytes, computer_id: str, username: str, kind: str, *parts: str) -> str:
    """Make the id of a value.

    Args:
        secret: The local secret.
        computer_id: The id of this computer.
        username: The local user.
        kind: What the value is.
        *parts: The value.

    Returns:
        An id that is the same in each report, starts with a letter and tells nothing about the value.
    """
    text = json.dumps(["skynet-remote/choice", computer_id, username, kind, *parts])
    return "c" + hmac.new(secret, text.encode(), hashlib.sha256).hexdigest()[:32]


def repository_folder(
    engine: Engine, limits: Limits, repository_id: str, *, computer_id: str, secret: bytes
) -> str | None:
    """Name the place of a repository's clone, which :func:`~.policy.check` needs for a new chat in a repository.

    Args:
        engine: The local database.
        limits: The limits of the user now.
        repository_id: The id from the phone.
        computer_id: As in :func:`read_choices`.
        secret: As in :func:`read_choices`.

    Returns:
        The path, or ``None`` for an id that is not known. The clone can be missing.
    """
    for repository in _repositories(engine, limits):
        if _opaque(secret, computer_id, limits.username, "repository", repository.name.lower()) == repository_id:
            return str(clone_folder(settings.local_state_dir, repository.name))
    return None


def read_choices(
    engine: Engine, limits: Limits, menu: Sequence[CatalogModel], *, computer_id: str, secret: bytes
) -> Choices:
    """Collect what this computer can run. It reads files and the database, so run it off the event loop.

    Args:
        engine: The local database.
        limits: The limits of the user now.
        menu: The models of the saved keys and of Skynet credit, from
            :func:`~core.api.local_model_menu.key_and_managed_models`.
        computer_id: The id of this computer.
        secret: A local secret that stays the same, such as the vault key. The ids are hashes with it.

    Returns:
        The choices.
    """
    opaque = partial(_opaque, secret, computer_id, limits.username)
    clis = [cli for cli in registry.known_clis() if _is(cli.id, ID)][:_MAX_CLIS]
    vault = ProviderKeyVault(engine=engine)
    # The run path uses this one key of each provider.
    paying = {key.provider: key for key in vault.run_keys(limits.username, verified_only=True)}
    own = [_cli_model(cli, row) for cli in clis for row in cli.rows]
    models: dict[str, Model] = {}
    for model in [*own, *(_menu_model(row, paying.get(row.byok_provider or "")) for row in menu)]:
        if model is None:
            continue
        model_id = (
            model.value if is_harmless(model.value, from_catalog=model.from_catalog) else opaque("model", model.value)
        )
        if model.key_id is not None:
            model = replace(model, key_id=opaque("key", model.key_id))
        if len(models) < _MAX_MODELS:
            models.setdefault(model_id, replace(model, id=model_id))
    return Choices(
        computer_id=computer_id,
        limits=limits,
        clis=tuple(clis),
        models=models,
        accounts={
            opaque("account", account.provider_id, account.id): account
            for cli in clis
            if cli.id in cli_accounts.VENDORS
            for account in _accounts(cli.id)
        },
        keys={
            opaque("key", key.id): key for key in vault.list_keys(limits.username).keys[:_MAX_ROWS] if not key.disabled
        },
        folders={
            folder.id: folder.path
            for folder in limits.folders[:_MAX_ROWS]
            if folder.kind != "clones"
            and limits.allows_folder(folder.path)
            # The chat itself refuses a folder that the person did not pick in the app.
            and is_picked(folder.path, settings.local_state_dir)
        },
        repositories={
            opaque("repository", repository.name.lower()): repository for repository in _repositories(engine, limits)
        },
        models_state=_models_state(clis, menu),
    )


def _models_state(clis: Sequence[KnownCli], menu: Sequence[CatalogModel]) -> str:
    """Tell whether the list of the models is complete, so that the phone never shows a missing model as gone.

    Args:
        clis: The CLIs.
        menu: The models of the saved keys and of Skynet credit.

    Returns:
        ``ready`` when each CLI that can run and the server gave their lists. ``loading`` while a missing list of a CLI
        is on its way, else ``unknown``.
    """
    missing = [cli for cli in clis if cli.installed and cli.enabled and not cli.is_listed]
    if any(cli.is_listing for cli in missing):
        return "loading"
    # Phone control needs the account link, and its catalog is never empty.
    return "unknown" if missing or all(row.byok_provider for row in menu) else "ready"


def _cli_model(cli: KnownCli, row: Mapping[str, Any]) -> Model:
    """Read a model that a CLI runs on its own plan.

    Args:
        cli: The CLI.
        row: Its menu row.

    Returns:
        The model, still without its id.
    """
    features = row["capabilities"]
    efforts = row["reasoning_efforts"] if "effort" in features else []
    return Model(
        id="",
        value=row["value"],
        label=_shown(row["label"], "Model"),
        paid_by="cli_plan",
        efforts=tuple(level for level in efforts if _is(level, EFFORT)),
        default_effort=None,
        fast="fast_mode" in features,
        modes=tuple(row["modes"]),
        plan="plan_mode" in features,
        cli_id=cli.id,
    )


def _menu_model(row: CatalogModel, key: ProviderKeyView | None) -> Model | None:
    """Read a model that Skynet's own agent runs on a saved key or on credit.

    Args:
        row: The menu row.
        key: The working key of the row's provider, or ``None``.

    Returns:
        The model, still without its id and with the real id of its key, or ``None`` when no chat can run it: the router takes a model of a key only
        with the name of the key in front.
    """
    provider = row.byok_provider
    if not row.available or (provider and not row.value.startswith(f"{provider}::")):
        return None
    efforts = tuple(level for level in row.reasoning_efforts or [] if _is(level, EFFORT))
    default = row.default_reasoning_effort
    # A key with an own endpoint lists what that server names, also under the name of OpenRouter.
    from_catalog = not provider or (key is not None and not key.api_base)
    return Model(
        id="",
        value=row.value,
        label=_shown(row.display_name or row.label, "Model"),
        paid_by="own_key" if provider else "skynet_credit",
        efforts=efforts,
        default_effort=default if default in efforts else None,
        # Nothing on this computer knows it, and to ask would be one request for each model.
        fast=False,
        modes=tuple(ChatMode),
        # Skynet's own agent has no plan mode.
        plan=False,
        key_id=key.id if key else None,
        from_catalog=from_catalog,
        images=row_sees_images(row) if from_catalog else None,
    )


def _accounts(provider_id: str) -> list[CliAccount]:
    """List the accounts of a CLI.

    Args:
        provider_id: The CLI.

    Returns:
        The accounts; none when the list is damaged, because nobody may guess who pays.
    """
    try:
        return cli_accounts.accounts(provider_id)
    except AccountError:
        return []


def _repositories(engine: Engine, limits: Limits) -> list[Repository]:
    """List the repositories that this computer knows, when the person approved the clones for the phone.

    The entry for the clones covers each repository that Skynet clones, also a clone that no chat uses. But the person
    can hide chats, so a repository whose chats are all hidden from the phone stays hidden, with its clone.

    A chat works in the clone as it is, so a clone has only the branch that it is on. A repository with no clone has
    the branches of the user's chats, because a question to GitHub can open a window of the keychain.

    Args:
        engine: The local database.
        limits: The limits.

    Returns:
        The repositories by name.
    """
    state, names, branches = settings.local_state_dir, dict[str, str](), dict[str, list[str]]()
    if not state or not limits.enabled or all(folder.kind != "clones" for folder in limits.folders):
        return []
    query = (
        select(
            AgentConversationModel.id,
            AgentConversationModel.repository,
            AgentConversationModel.repo_branch,
            AgentConversationModel.extra_repositories,
        )
        .where(AgentConversationModel.username == limits.username, AgentConversationModel.repo_provider == "github")
        .order_by(AgentConversationModel.updated_at.desc())
    )
    hidden: set[str] = set()
    with Session(engine) as session:
        for chat_id, repository, branch, extras in session.execute(query):
            used = [
                (repository, branch),
                *((extra.get("repository"), extra.get("repo_branch")) for extra in extras or []),
            ]
            for name, on in used:
                if not name:
                    continue
                key = name.lower()
                if not limits.chats.get(chat_id, limits.all_chats):
                    hidden.add(key)
                    continue
                names.setdefault(key, name)
                known = branches.setdefault(key, [])
                if on and on not in known:
                    known.append(on)
    hidden -= names.keys()
    # The names of the folders are in lower case, so the name from a chat wins.
    for folder in Path(state, CLONES_FOLDER).glob("*/*"):
        name = f"{folder.parent.name}/{folder.name}"
        if name.lower() not in hidden:
            names.setdefault(name.lower(), name)
    found = []
    for key, name in names.items():
        try:
            allowed = limits.allows_folder(str(clone_folder(state, name)))
            clone = existing_clone(state, name)
        except WorkspaceError:
            continue
        usable = [_branch(clone)] if clone else branches.get(key, [])
        usable = [branch for branch in usable if branch is not None and _is(branch, BRANCH)][:_MAX_BRANCHES]
        if allowed and usable:
            found.append(Repository(name, tuple(usable)))
    return sorted(found, key=lambda repository: repository.name.lower())[:_MAX_REPOSITORIES]


def is_on_branch(choice: Choice) -> bool:
    """Tell whether the clone of a new chat is on the branch that the phone chose.

    Args:
        choice: The choice.

    Returns:
        False only for a clone on another branch or on no branch.
    """
    if choice.repository is None:
        return True
    clone = existing_clone(settings.local_state_dir, choice.repository)
    return clone is None or _branch(clone) == choice.branch


def _branch(clone: Path) -> str | None:
    """Read the branch that a clone is on, with no git command.

    Args:
        clone: The folder.

    Returns:
        The branch, or ``None`` when the clone is on no branch.
    """
    try:
        with open_below(clone, ".git/HEAD") as file:
            head = file.read(1024).decode("utf-8", "replace").strip()
    except OSError:
        return None
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else None


def known_sign_in(provider_id: str, account: CliAccount | None) -> bool | None:
    """Tell from memory whether an account of a CLI is signed in.

    Args:
        provider_id: The CLI.
        account: The account, or ``None`` for a CLI with one account only.

    Returns:
        The answer, or ``None`` when nobody asked the CLI.
    """
    account_id = account.id if account else cli_accounts.FIRST
    said = registry.known_sign_in(provider_id, account_id)
    if said is None and account and (account.email or cli_quota.cached_account(provider_id, account_id)):
        return True
    return said


def _cli_sign_in(cli: KnownCli, accounts: Sequence[CliAccount]) -> str:
    """Tell whether somebody is signed in to a CLI.

    Args:
        cli: The CLI.
        accounts: Its accounts; empty for a CLI with one account only.

    Returns:
        ``yes`` when one account that is not paused is signed in, ``no`` when none is, else ``unknown``.
    """
    states = [known_sign_in(cli.id, account) for account in accounts if not account.paused] or [
        known_sign_in(cli.id, None)
    ]
    if True in states:
        return "yes"
    return "unknown" if None in states else "no"


def _quota(account: CliAccount) -> tuple[str, int | None]:
    """Tell from the last answer of the CLI how much of a plan is left.

    Args:
        account: The account.

    Returns:
        ``used_up``, ``low``, ``ok`` or ``unknown``. A limit that is used up stays so until its reset, also when the
        answer is old. Then the time of that reset in milliseconds since 1970, when it is known.
    """
    with cli_quota._cache_lock:
        kept = cli_quota._last_good.get(cli_quota._account_key(account.provider_id, account.id))
    if kept is None or not kept[1]["windows"] or cli_quota._reset_passed(kept[1]):
        return "unknown", None
    windows = kept[1]["windows"]
    full = [window["resets_at"] for window in windows if window["used_percent"] >= 100]
    if full:
        # The account works again only after the last of these resets.
        ends = [int(datetime.fromisoformat(reset).timestamp() * 1000) for reset in full if reset]
        return "used_up", max(ends) if len(ends) == len(full) else None
    if time.monotonic() - kept[0] > cli_quota._GOOD_QUOTA_SECONDS:
        return "unknown", None
    return "low" if any(window["used_percent"] >= _LOW_PERCENT for window in windows) else "ok", None


def _default_model(choices: Choices) -> str | None:
    """Find the model that a new chat gets with no choice, by the rule of the desktop menu: the first one that can run.

    Args:
        choices: What this computer can run.

    Returns:
        The id of the model, or ``None``.
    """
    for model in choices.models.values():
        if model.cli_id is None:
            return model.id
        try:
            account = _account(choices, model, None)
        except ChoiceError:
            continue
        if not _is_signed_out(model.cli_id, known_sign_in(model.cli_id, account)):
            return model.id
    return None


def _is_signed_out(cli_id: str, answer: bool | None) -> bool:
    """Tell whether a chat may not start a CLI because of its sign-in.

    Args:
        cli_id: The CLI.
        answer: Whether somebody is signed in, or ``None`` when nobody knows.

    Returns:
        True also for an unknown sign-in of Antigravity: its start would open the browser.
    """
    return answer is False or (answer is None and cli_id == _ANTIGRAVITY)


def _model_rows(models: Iterable[Model]) -> list[dict[str, Any]]:
    """Write models for the phone.

    Args:
        models: The models.

    Returns:
        A value of the schema ``MODELS``.
    """
    return [
        {
            "model": model.id,
            "label": model.label,
            "paid_by": model.paid_by,
            "efforts": list(model.efforts),
            "fast": model.fast,
            "permission_modes": list(model.modes),
            "plan_mode": model.plan,
            **({"cli_id": model.cli_id} if model.cli_id else {}),
            **({"default_effort": model.default_effort} if model.default_effort else {}),
            **({"key_id": model.key_id} if model.key_id else {}),
            **({"images": model.images} if model.images is not None else {}),
        }
        for model in models
    ]


def chat_models(choices: Choices, value: str | None) -> dict[str, Any]:
    """Write the models that a present chat can change to, for ``controls.read`` (SKY-1728).

    A chat of a CLI stays with that CLI, and a chat of Skynet's own agent stays with that agent. The real value of a
    model that the phone then sends is ``choices.models[id].value``.

    Args:
        choices: What this computer can run.
        value: The real model value of the chat, or ``None`` for the default of Skynet's own agent.

    Returns:
        ``models``, and ``model`` when the present model is one of them.
    """
    found = registry.resolve(value)
    cli_id = found[0].provider_id if found else None
    mine = [model for model in choices.models.values() if model.cli_id == cli_id]
    present = next((model.id for model in mine if model.value == value), None)
    return {"models": _model_rows(mine), **({"model": present} if present else {})}


def report(choices: Choices, *, name: str, app_version: str, limits: Mapping[str, Any]) -> dict[str, Any]:
    """Write the answer to ``new_chat.capabilities``.

    Args:
        choices: What this computer can run.
        name: The name of this computer.
        app_version: The version of the app.
        limits: The answer to ``limits.read``. Only its folders change: a new chat takes one that it can work in.

    Returns:
        A value of the schema ``CAPABILITIES``.
    """
    sandbox, default = command_sandbox.remembered(), _default_model(choices)
    names = {cli.id: _shown(cli.name, cli.id, typed=True) for cli in choices.clis}
    accounts: dict[str, list[CliAccount]] = {}
    account_rows = []
    for account_id, account in choices.accounts.items():
        mine = accounts.setdefault(account.provider_id, [])
        mine.append(account)
        quota, until = _quota(account)
        account_rows.append(
            {
                "account_id": account_id,
                "cli_id": account.provider_id,
                "name": _shown(account.name, f"{names[account.provider_id]} {len(mine)}"[:_NAME_CHARS], typed=True),
                "default": account.default,
                "paused": account.paused,
                "quota": quota,
                # Nobody knows when a person ends a pause.
                **({"paused_until": until} if until is not None and not account.paused else {}),
            }
        )
    return {
        "computer": {
            "computer_id": choices.computer_id,
            "name": _shown(name, "Computer"),
            "platform": _PLATFORMS.get(sys.platform, "linux"),
            "app_version": app_version,
            "sandbox": "unknown" if sandbox is None else "on" if sandbox else "off",
        },
        "clis": [
            {
                "cli_id": cli.id,
                "name": names[cli.id],
                "installed": cli.installed,
                "enabled": cli.enabled,
                "signed_in": _cli_sign_in(cli, accounts.get(cli.id, [])),
                "steer": "into_turn" if cli.steers else "none",
            }
            for cli in choices.clis
        ],
        "models": _model_rows(choices.models.values()),
        "models_state": choices.models_state,
        "accounts": account_rows,
        "saved_keys": [
            {
                "key_id": key_id,
                "label": _shown(key.label, _shown(key.provider, "Key", typed=True), typed=True),
                "provider": _shown(key.provider, "Key", typed=True),
                "last4": key.last4[-4:],
                "state": {STATUS_VERIFIED: "ok", STATUS_INVALID: "refused"}.get(key.status, "unknown"),
            }
            for key_id, key in choices.keys.items()
        ],
        "repositories": [
            {
                "repository_id": repository_id,
                "name": repository.name,
                # No ``default_branch``: only GitHub knows it, and the newest chat can be on another one.
                "branches": list(repository.branches),
            }
            for repository_id, repository in choices.repositories.items()
        ],
        "limits": {
            **limits,
            "folders": [
                {"folder_id": folder_id, "name": _shown(Path(path).name, "Folder")}
                for folder_id, path in choices.folders.items()
            ],
        },
        **({"default_model": default} if default else {}),
    }


def resolve(
    choices: Choices,
    body: Mapping[str, Any],
    *,
    signed_in: Callable[[str, CliAccount | None], bool | None] = known_sign_in,
) -> Choice:
    """Turn the ids of a ``new_chat.start`` body into real values, and check each one again.

    Args:
        choices: What this computer can run now. Do not keep them from an earlier report.
        body: The body, in the form of the contract.
        signed_in: Tells whether an account of a CLI is signed in. It gets no account for a CLI with one only.

    Returns:
        The real values.

    Raises:
        ChoiceError: A choice is not allowed or not there any more.
    """
    limits = choices.limits
    folder, repository, branch = _place(choices, body)
    model = choices.models.get(body["model"])
    if model is None:
        raise ChoiceError("model_not_found")
    mode = ChatMode(body["permission_mode"])
    if not limits.allows_mode(mode):
        raise ChoiceError("full_access_off" if mode is ChatMode.FULL_ACCESS else "mode_above_limit")
    effort = body.get("effort")
    if (
        mode not in model.modes
        or (effort is not None and effort not in model.efforts)
        or (body["fast"] and not model.fast)
        or (body["plan_mode"] and not model.plan)
    ):
        raise ChoiceError("model_not_found")
    account = _account(choices, model, body.get("account_id"))
    if model.cli_id is not None:
        answer = signed_in(model.cli_id, account)
        if _is_signed_out(model.cli_id, answer):
            raise ChoiceError("cli_signed_out")
    if model.paid_by == "own_key" and model.key_id is None:
        raise ChoiceError("key_not_working")
    return Choice(
        model=model,
        effort=effort,
        fast=body["fast"],
        plan=body["plan_mode"],
        mode=mode,
        account=account,
        folder=folder,
        repository=repository,
        branch=branch,
    )


def _place(choices: Choices, body: Mapping[str, Any]) -> tuple[str, str | None, str | None]:
    """Find where the new chat works.

    Args:
        choices: What this computer can run now.
        body: The body.

    Returns:
        The folder, and the repository with its branch when the phone chose one.

    Raises:
        ChoiceError: The place is not approved, or the branch is not there.
    """
    if "repository" not in body:
        folder = choices.folders.get(body["folder_id"])
        if folder is None:
            raise ChoiceError("folder_not_allowed")
        return folder, None, None
    wanted = body["repository"]
    repository = choices.repositories.get(wanted["repository_id"])
    if repository is None:
        raise ChoiceError("repository_not_allowed")
    if wanted["branch"] not in repository.branches:
        raise ChoiceError("branch_not_found")
    return str(clone_folder(settings.local_state_dir, repository.name)), repository.name, wanted["branch"]


def _account(choices: Choices, model: Model, account_id: str | None) -> CliAccount | None:
    """Find the account that pays for a CLI chat.

    Args:
        choices: What this computer can run now.
        model: The model.
        account_id: The id from the phone, or ``None`` for the default account.

    Returns:
        The account, or ``None`` for a model that has no accounts.

    Raises:
        ChoiceError: The CLI cannot run, or the account cannot pay for this model.
    """
    if model.cli_id is not None and not any(
        cli.id == model.cli_id and cli.installed and cli.enabled for cli in choices.clis
    ):
        raise ChoiceError("model_not_found")
    if account_id is None and model.cli_id not in cli_accounts.VENDORS:
        return None
    mine = {key: account for key, account in choices.accounts.items() if account.provider_id == model.cli_id}
    account = (
        mine.get(account_id) if account_id is not None else next((one for one in mine.values() if one.default), None)
    )
    if account is None:
        raise ChoiceError("account_not_found")
    if account.paused:
        raise ChoiceError("account_paused")
    if registry.account_lacks_model(account.provider_id, account.id, model.value):
        raise ChoiceError("model_not_found")
    return account
