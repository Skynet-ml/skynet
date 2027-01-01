"""Keep several accounts (subscriptions) of Claude Code, Codex, Pi, OpenCode, fx, Droid and Antigravity on this Mac.

Each added account is one empty private folder that the vendor's own CLI signs in to:
``CLAUDE_CONFIG_DIR`` for Claude Code, ``CODEX_HOME`` for Codex, ``PI_CODING_AGENT_DIR`` for Pi,
``XDG_DATA_HOME`` for OpenCode, ``FX_HOME`` for fx, ``FACTORY_HOME_OVERRIDE`` for Droid and ``GEMINI_HOME`` for
Antigravity. The present sign-in is the first account, :data:`FIRST`; it has no folder here, and nothing here
changes it. The list is
``<local_state_dir>/cli-accounts/accounts.json`` and holds no path and no secret. It keeps the last
known email of each sign-in, which is what the app shows for an account.

A chat keeps its choice in its own folder (:data:`CHOICE_FILE`), apart from the CLI session
file, which a failed turn deletes. :func:`choose` is the one place that decides a chat's
account, and :func:`folder_env` the one place that names its folder, so a turn, a subagent, a
terminal tab and the skills give the same answer.

A file that cannot be read is an error and stays as it is: Skynet must not guess who pays. Only
an account that the user picks repairs a chat, and the damaged file is then kept under a new name.

Nothing here reads, copies, moves or logs a credential. Sign-in, sign-out and status are the
vendor's own commands. Only the exit code of a command is read, the email that Claude Code's status
command prints, the ids of the stored sign-ins that Pi and OpenCode print, and the kind of sign-in
that fx prints; no output is logged, as it can name the user. Antigravity has no such commands: Skynet looks whether
the token files of an account's folder are there, and a sign-out deletes them. It never opens them. Droid works
the same way (see :mod:`.droid_credentials`); only the read of its usage opens the sign-in.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, TypeVar

from core.config import settings
from core.local import cli_secrets, cli_settings, droid_credentials, wsl_engine
from core.local.chat_providers import antigravity_sign_in, kept_clis
from core.local.claude_code import find_cli, search_path
from core.local.cli_login_folders import claude_login_token
from core.local.cli_probe import cli_env, cli_folder_env
from core.platform_compat import IS_WINDOWS, is_link, kill_tree, new_group_kwargs

logger = logging.getLogger(__name__)

# The user's present sign-in. Its folder is the vendor's own, so nothing here signs it out.
FIRST = "first"

# Factory Droid, an agent of the ACP registry.
DROID = "acp:factory-droid"

CHOICE_FILE = "cli-accounts.json"
_SESSION_FILE = "cli-session.json"
# In the choice file: the account of this CLI was in a damaged file, so the user must pick again.
_LOST = ""
# In the choice file, before a provider id: the user's pick for subagents. It is apart from the chat's own
# account, whose change ends the CLI's session.
_PICK = "subagent:"
MAX_ACCOUNTS = 20
# Codex reports a limit without its reset time, so its account is tried again after this time.
_UNKNOWN_RESET_SECONDS = 3600.0
# A reset time in the past would offer the same account again at once.
_SHORTEST_LIMIT_SECONDS = 60.0
_STATUS_SECONDS = 20.0
_LOGOUT_SECONDS = 30.0
# A program on Windows needs these to start, to use the network and to find the user's folders. None holds a secret.
_WINDOWS_ENV = frozenset(
    {
        "APPDATA",
        "COMSPEC",
        "HOMEDRIVE",
        "HOMEPATH",
        "LOCALAPPDATA",
        "PATHEXT",
        "PROGRAMDATA",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERNAME",
        "USERPROFILE",
        "WINDIR",
    }
)


@dataclass(frozen=True)
class _Vendor:
    """The folder variables and the account commands of a CLI whose terms allow several accounts."""

    binary: str
    folder_variable: str
    login: tuple[str, ...]
    logout: tuple[str, ...]
    status: tuple[str, ...]
    # Each further variable that the account needs, and its path inside the account's folder.
    paths: tuple[tuple[str, str], ...] = ()
    # For a CLI that keeps one sign-in per model provider: reads the answer of ``status``, and gives the
    # arguments that end each stored sign-in, or ``None`` when the answer does not tell.
    stored: Callable[[subprocess.CompletedProcess[str]], list[tuple[str, ...]] | None] | None = None
    # For a CLI whose ``status`` tells about one model provider only: the name of each one for ``logout``, and
    # the variables that make ``status`` tell about it.
    backends: tuple[tuple[str, dict[str, str]], ...] = ()
    # What an added account sets besides its folders. The first account keeps the user's own value.
    fixed: tuple[tuple[str, str], ...] = ()

    @property
    def variables(self) -> tuple[str, ...]:
        """Return each folder variable that an added account sets.

        Returns:
            The names.
        """
        return (self.folder_variable, *(name for name, _ in self.paths))


# No model provider has this name, so ``pi auth logout`` ends no sign-in and lists the stored ones instead.
_PI_NO_PROVIDER = "skynet-account-status"
_PI_STORED = re.compile(r"^Stored credentials: (.+)$", re.MULTILINE)
_PI_PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _pi_stored(ended: subprocess.CompletedProcess[str]) -> list[tuple[str, ...]] | None:
    """Read which model providers Pi keeps a sign-in for. Pi prints their ids, and no secret.

    Args:
        ended: The ended ``pi auth logout`` for a provider that does not exist.

    Returns:
        The arguments that end each sign-in, or ``None`` for an older Pi without the command.
    """
    found = _PI_STORED.search(ended.stderr or "")
    if ended.returncode != 1 or found is None:
        return None
    if found[1].strip() == "none":
        return []
    names = [name.strip() for name in found[1].split(",")]
    return [(name,) for name in names] if all(_PI_PROVIDER.fullmatch(name) for name in names) else None


def _opencode_stored(ended: subprocess.CompletedProcess[str]) -> list[tuple[str, ...]] | None:
    """Read which sign-ins OpenCode keeps. A key in an environment variable is none of the account's own.

    Args:
        ended: The ended ``opencode auth list``, which prints ids and labels, and no secret.

    Returns:
        The arguments that end each sign-in, or ``None`` for an older OpenCode, which prints no JSON.
    """
    try:
        listed = json.loads(ended.stdout or "") if ended.returncode == 0 else None
        if not isinstance(listed, list):
            return None
        stored = [
            (integration["id"], connection["id"])
            for integration in listed
            for connection in integration["connections"]
            if connection["type"] == "credential"
        ]
    except (ValueError, KeyError, TypeError):
        return None
    # An id that starts with a dash would be an option of the logout command.
    if not all(isinstance(part, str) and part and not part.startswith("-") for ids in stored for part in ids):
        return None
    return list(stored)


# fx.sh/docs/getting-started/authentication: what ``auth`` says for a sign-in that fx keeps in its own folder.
_FX_KEPT = {
    "fx login",
    "stored API key (profile file)",
    "stored API key (macOS Keychain)",
    "Google AI Ultra plan",
    "Codex subscription",
    "Grok subscription",
}


def _fx_stored(ended: subprocess.CompletedProcess[str]) -> list[tuple[str, ...]] | None:
    """Read whether fx keeps a sign-in for one model provider. ``backends`` has the name that ends it.

    Args:
        ended: The ended ``fx status --json``, which prints the kind of sign-in, and no secret.

    Returns:
        One entry for a kept sign-in, none for no sign-in, or ``None`` when the answer does not tell. A key in a
        variable can hide a kept sign-in, and ``Gemini API key`` stands for a variable and for a kept key.
    """
    try:
        printed = json.loads(ended.stdout or "") if ended.returncode == 0 else None
    except ValueError:
        return None
    auth = printed.get("auth") if isinstance(printed, dict) else None
    if auth == "missing":
        return []
    return [()] if isinstance(auth, str) and auth in _FX_KEPT else None


# The CLIs that can have several accounts. The app offers no second account for the others:
#
# * GitHub Copilot: ``COPILOT_HOME`` moves its folder, but an empty folder can fall back to the GitHub CLI's
#   user, and no command tells which user is signed in. An added account could then use the first one's plan.
# * Muse: it has no folder variable of its own, and a separate sign-in in another folder is not proven.
# * Kiro: a separate sign-in in another folder is not proven.
VENDORS = {
    "claude-code": _Vendor(
        "claude",
        "CLAUDE_CONFIG_DIR",
        ("auth", "login"),
        ("auth", "logout"),
        ("auth", "status"),
    ),
    "codex-cli": _Vendor("codex", "CODEX_HOME", ("login",), ("logout",), ("login", "status")),
    # Pi has no login command without a provider name: ``host_login`` types ``/login`` in its terminal UI.
    "pi": _Vendor(
        "pi", "PI_CODING_AGENT_DIR", (), ("auth", "logout"), ("auth", "logout", _PI_NO_PROVIDER), stored=_pi_stored
    ),
    # The settings and the cache stay in the usual folders, so the user's MCP servers and skills still load.
    # ``--standalone`` keeps the commands away from a background server, which can belong to another account.
    "opencode": _Vendor(
        "opencode",
        "XDG_DATA_HOME",
        ("auth", "login"),
        ("auth", "logout", "--standalone"),
        ("auth", "list", "--standalone", "--format", "json"),
        # ``OPENCODE_DB`` holds the sign-ins too, and an absolute path there would win over ``XDG_DATA_HOME``.
        (("XDG_STATE_HOME", "state"), ("OPENCODE_DB", "opencode/opencode.db")),
        _opencode_stored,
    ),
    # Without the last variable fx keeps each sign-in in the login keychain, which all accounts share. fx then
    # writes it to a file in the account's folder. ``FX_MODEL`` lets it answer for a provider with no saved model.
    #
    # An fx chat does not move to another account at a usage limit: for the provider's ``insufficient_quota``, as for
    # any other refused call, fx sends only the JSON-RPC error -32603 ``ModelError`` or free text. ``fx logout`` ends
    # each login, but no command removes a saved AI Gateway key; the sign-out then fails, and the app says so.
    "fx": _Vendor(
        "fx",
        "FX_HOME",
        ("login",),
        ("logout",),
        ("status", "--json"),
        stored=_fx_stored,
        backends=tuple(
            (name, {"FX_PROVIDER": provider, "FX_MODEL": "default"})
            for name, provider in (("vercel", "gateway"), ("google", "google"), ("codex", "codex"), ("grok", "grok"))
        ),
        fixed=(("FX_DISABLE_KEYCHAIN", "1"),),
    ),
    # It has no account commands. A signed-out ``agy`` opens a browser, and ``agy logout`` clears the keyring of every
    # account, so nothing here starts it. The two last variables keep the sign-in in files in the account's folder;
    # without them all accounts share the keyring.
    "antigravity": _Vendor(
        "agy",
        "GEMINI_HOME",
        (),
        (),
        (),
        fixed=(("AGY_ACP_FORCE_FILE_STORAGE", "1"), ("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "1")),
    ),
    # It has no account commands: the user signs in in its terminal UI. The variable moves its whole home, so an
    # added account gets links to the user's setup.
    DROID: _Vendor("droid", "FACTORY_HOME_OVERRIDE", (), (), ()),
}


@dataclass(frozen=True)
class CliAccount:
    """One account of a CLI.

    Attributes:
        id: :data:`FIRST`, or the random id that also names the account's folder.
        provider_id: The CLI's chat provider.
        name: A name that an older Skynet asked the user for; empty for a newer account.
        default: Whether new chats use it: the highest account in the user's order that can work.
        paused: Whether new chats and subagents must not use it.
        email: The last known email of its sign-in; empty when it is signed out or the CLI gives none.
        limited_until: When its usage limit resets, in epoch seconds; 0 without a limit.
        vendor_id: The vendor's own id of the signed-in account, for the usage count; empty when it is not known.
        window_limits: When the limit of one model resets, by the CLI's name for the limit window. The
            account still works with its other models.
    """

    id: str
    provider_id: str
    name: str
    default: bool = False
    paused: bool = False
    email: str = ""
    limited_until: float = 0.0
    vendor_id: str = ""
    window_limits: dict[str, float] = field(default_factory=dict)

    @property
    def limited(self) -> bool:
        """Tell whether the account is at its usage limit now.

        Returns:
            Whether its limit did not reset yet.
        """
        return self.limited_until > time.time()

    def limited_for(self, window: str | None) -> bool:
        """Tell whether the account is at the limit that stopped a chat.

        Args:
            window: The limit window of one model, or ``None`` for the whole account.

        Returns:
            Whether the account, or its use of that model, did not reset yet.
        """
        return self.limited or (window is not None and self.window_limits.get(window, 0.0) > time.time())

    @property
    def label(self) -> str:
        """Return what the app shows for the account.

        Returns:
            The email, else the name from an older Skynet, else an empty string.
        """
        return self.email or self.name


class AccountError(Exception):
    """An account that cannot be used or changed; ``reason`` is a stable code for the app."""

    def __init__(self, reason: str, name: str = "", account_id: str = "") -> None:
        """Keep the reason.

        Args:
            reason: ``unknown_provider``, ``removed``, ``paused``, ``unreadable`` (the account list),
                ``chat_unreadable`` (the account of this chat), ``signed_out``, ``too_many``, ``first_account``,
                ``not_installed``, ``logout_failed``, ``not_available`` (on Windows or in WSL) or ``env_secret`` (a
                variable whose value cannot be read from the password manager).
            name: The account's :attr:`CliAccount.label`, when it is known. The variable for ``env_secret``.
            account_id: The account's id, for ``signed_out`` and ``paused``.
        """
        super().__init__(reason)
        self.reason = reason
        self.name = name
        self.account_id = account_id


# Guards the list file and the marks below: routes and turns run on several threads.
_lock = threading.RLock()
_signing_out: set[tuple[str, str]] = set()
_Answer = TypeVar("_Answer")
# How often each account's sign-in changed, so an answer from before a change is not saved.
_sign_ins: Counter[tuple[str, str]] = Counter()
# Called with the provider and the account around each sign-in or sign-out of an added account.
# ``cli_quota`` imports this module, so it adds itself here.
login_change_listeners: list[Callable[[str, str], None]] = []


def _root() -> Path | None:
    """Return the folder of the list and the account folders.

    Returns:
        The folder, or ``None`` outside the Mac app.
    """
    return Path(settings.local_state_dir).absolute() / "cli-accounts" if settings.local_state_dir else None


def _read() -> dict[str, list[CliAccount]]:
    """Read the saved accounts by provider; the first account is not in the result until it was saved.

    Returns:
        The accounts of each provider in :data:`VENDORS`.

    Raises:
        AccountError: ``unreadable`` for a file that exists and is not a whole, valid list. A list with
            a part left out would move chats to another account, or lose accounts at the next save.
    """
    root = _root()
    if root is None:
        return {provider_id: [] for provider_id in VENDORS}
    try:
        data = json.loads((root / "accounts.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as error:
        raise AccountError("unreadable") from error
    if not isinstance(data, dict):
        raise AccountError("unreadable")
    return {provider_id: _rows(provider_id, data.get(provider_id, [])) for provider_id in VENDORS}


def _rows(provider_id: str, rows: Any) -> list[CliAccount]:
    """Check the saved accounts of one provider.

    Args:
        provider_id: The provider.
        rows: The provider's value in the file.

    Returns:
        The accounts.

    Raises:
        AccountError: ``unreadable`` when a row is not an account.
    """
    if not isinstance(rows, list):
        raise AccountError("unreadable")
    found = []
    for row in rows:
        if not (isinstance(row, dict) and _valid_id(row.get("id")) and isinstance(row.get("name"), str)):
            raise AccountError("unreadable")
        if not all(isinstance(row.get(flag), bool) for flag in ("default", "paused")):
            raise AccountError("unreadable")
        email = row.get("email")
        limited_until = row.get("limited_until")
        windows = row.get("window_limits")
        found.append(
            CliAccount(
                row["id"],
                provider_id,
                row["name"],
                default=row["default"],
                paused=row["paused"],
                email=email if isinstance(email, str) else "",
                limited_until=float(limited_until) if isinstance(limited_until, int | float) else 0.0,
                vendor_id=vendor_id if isinstance(vendor_id := row.get("vendor_id"), str) else "",
                window_limits={name: float(at) for name, at in windows.items() if isinstance(at, int | float)}
                if isinstance(windows, dict)
                else {},
            )
        )
    # A list from before the order was the priority: the account that new chats used goes to the top.
    if any("limited_until" not in row for row in rows):
        found.sort(key=lambda account: not account.default)
    return found


def _valid_id(value: Any) -> bool:
    """Tell whether a value is an id that Skynet made, so it is safe as a folder name.

    Args:
        value: The value.

    Returns:
        Whether it is :data:`FIRST` or 32 lowercase hex digits.
    """
    return isinstance(value, str) and (value == FIRST or (len(value) == 32 and set(value) <= set("0123456789abcdef")))


def _write(saved: dict[str, list[CliAccount]]) -> None:
    """Write the list through a temporary file, so a crash never leaves half a file.

    Args:
        saved: The accounts by provider.
    """
    root = _root()
    if root is None:
        raise AccountError("unknown_provider")
    _private_dir(root)
    body = {provider_id: [asdict(account) for account in rows] for provider_id, rows in saved.items()}
    handle, name = tempfile.mkstemp(dir=root, prefix="accounts.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(body))
        tmp.replace(root / "accounts.json")
    finally:
        tmp.unlink(missing_ok=True)


def _private_dir(path: Path) -> None:
    """Make a folder that only the user can open.

    Args:
        path: The folder.

    Raises:
        AccountError: ``unreadable`` for a link, as the change would go to a folder elsewhere.
    """
    if is_link(path):
        raise AccountError("unreadable")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def _complete(provider_id: str, rows: list[CliAccount]) -> list[CliAccount]:
    """Add the first account when it is missing, and make the highest usable account the default.

    Args:
        provider_id: The provider.
        rows: The saved accounts, in the user's order.

    Returns:
        Every account of the provider, in the user's order.
    """
    ordered = rows if any(row.id == FIRST for row in rows) else [CliAccount(FIRST, provider_id, ""), *rows]
    active = [row for row in ordered if not row.paused] or ordered
    # Without the switch setting, a chat stays on the user's first account and shows the CLI's own limit error.
    moves = cli_settings.switches_accounts(provider_id)
    usable = [row for row in active if not (moves and row.limited)]
    # An account below the top one takes over without the user, so one with a known sign-in goes first.
    signed_in_first = sorted(usable, key=lambda row: row is not active[0] and not row.email)
    default = (signed_in_first or active)[0].id
    return [replace(row, default=row.id == default, paused=row.paused and row.id != default) for row in ordered]


def accounts(provider_id: str) -> list[CliAccount]:
    """List a provider's accounts.

    Args:
        provider_id: The provider.

    Returns:
        The accounts in the user's order; a provider with one account only gives that one.

    Raises:
        AccountError: ``unreadable``.
    """
    return _complete(provider_id, _read().get(provider_id, []))


def find(provider_id: str, account_id: str) -> CliAccount:
    """Return one account.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The account.

    Raises:
        AccountError: ``removed`` when there is no such account, or ``unreadable``.
    """
    for account in accounts(provider_id):
        if account.id == account_id:
            return account
    raise AccountError("removed")


def _change(provider_id: str, edit: Callable[[list[CliAccount]], list[CliAccount]]) -> list[CliAccount]:
    """Change a provider's accounts and save them.

    Args:
        provider_id: The provider.
        edit: Makes the new list from the present one.

    Returns:
        The new accounts.

    Raises:
        AccountError: ``unknown_provider`` for a CLI with one account only, ``unreadable``, or what
            ``edit`` raises.
    """
    if provider_id not in VENDORS or _root() is None:
        raise AccountError("unknown_provider")
    with _lock:
        saved = _read()
        saved[provider_id] = _complete(provider_id, edit(_complete(provider_id, saved[provider_id])))
        _write(saved)
        return saved[provider_id]


def add(provider_id: str) -> CliAccount:
    """Add an account with a new empty private folder. The user signs in to it afterwards.

    Args:
        provider_id: The provider.

    Returns:
        The account.

    Raises:
        AccountError: ``unknown_provider``, ``too_many`` or ``unreadable``.
    """
    account = CliAccount(uuid.uuid4().hex, provider_id, "")
    made: list[Path] = []

    def edit(rows: list[CliAccount]) -> list[CliAccount]:
        """Make the folder and append the account.

        Args:
            rows: The present accounts.

        Returns:
            The new accounts.
        """
        if len(rows) >= MAX_ACCOUNTS:
            raise AccountError("too_many")
        folder = _folder_path(provider_id, account.id)
        _private_dir(folder.parent.parent)
        _private_dir(folder.parent)
        _private_dir(folder)
        made.append(folder)
        return [*rows, account]

    try:
        _change(provider_id, edit)
    except BaseException:
        # A folder that no list names would stay for ever.
        for path in made:
            path.rmdir()
        raise
    return account


def keep_vendor_id(provider_id: str, account_id: str, vendor_id: str, generation: int) -> None:
    """Save the vendor's own id of an account's sign-in, so its use counts for it in every folder.

    A sign-out does not clear it, because the earlier use still belongs to the account.

    Args:
        provider_id: The provider.
        account_id: The account.
        vendor_id: The id, or an empty string when the vendor gives none for this sign-in.
        generation: The :func:`sign_in_generation` from before the CLI gave the id.
    """
    try:
        with _lock:
            if (
                generation == sign_in_generation(provider_id, account_id)
                and find(provider_id, account_id).vendor_id != vendor_id
            ):
                _change(
                    provider_id,
                    lambda rows: [replace(row, vendor_id=vendor_id) if row.id == account_id else row for row in rows],
                )
    except (AccountError, OSError):
        # Without the id, the use counts for the account of its folder.
        logger.warning("The id of a CLI account was not saved.")


def keep_email(provider_id: str, account_id: str, email: str, generation: int | None = None) -> None:
    """Save the email of an account's sign-in, so the app shows it without asking the CLI again.

    Args:
        provider_id: The provider.
        account_id: The account.
        email: The email, or an empty string to forget it.
        generation: The :func:`sign_in_generation` from before the CLI gave the email. The email is not
            saved when the sign-in changed after it.
    """
    try:
        with _lock:
            if generation is not None and generation != sign_in_generation(provider_id, account_id):
                return
            # An answer that comes during a sign-out must not bring the email back.
            if email and is_leaving(provider_id, account_id):
                return
            if find(provider_id, account_id).email != email:
                _change(
                    provider_id,
                    lambda rows: [replace(row, email=email) if row.id == account_id else row for row in rows],
                )
    except (AccountError, OSError):
        # The email is only a label, so the caller's own answer still counts.
        logger.warning("The email of a CLI account was not saved.")


def _resumed(account: CliAccount) -> CliAccount:
    """Let an account work again, as the user put it on top by hand.

    Args:
        account: The account.

    Returns:
        The account without its pause and its limits.
    """
    return replace(account, paused=False, limited_until=0.0, window_limits={})


def reorder(provider_id: str, account_ids: list[str]) -> list[CliAccount]:
    """Save the user's order: new chats use the highest account that can work.

    Args:
        provider_id: The provider.
        account_ids: Every account of the provider, the most important one first.

    Returns:
        The provider's accounts after the change.

    Raises:
        AccountError: ``removed`` when the ids are not the present accounts, or ``unreadable``.
    """

    def edit(rows: list[CliAccount]) -> list[CliAccount]:
        """Put the accounts in the new order.

        Args:
            rows: The present accounts.

        Returns:
            The new accounts.
        """
        by_id = {row.id: row for row in rows}
        if len(account_ids) != len(rows) or set(account_ids) != set(by_id):
            raise AccountError("removed")
        top, *rest = (by_id[account_id] for account_id in account_ids)
        return [top if top.id == rows[0].id else _resumed(top), *rest]

    return _change(provider_id, edit)


def mark_limited(
    provider_id: str, account_id: str, resets_at: float | None, window: str | None = None
) -> list[CliAccount]:
    """Remember that an account is at its usage limit, so the next one takes over.

    Several limits can stop one account, so the latest reset counts.

    Args:
        provider_id: The provider.
        account_id: The account at its limit.
        resets_at: When the limit resets, in epoch seconds, or ``None``.
        window: The limit window when it stops one model only, or ``None`` when it stops the account.

    Returns:
        The provider's accounts after the change.

    Raises:
        AccountError: ``unknown_provider`` for a CLI with one account only, or ``unreadable``.
    """
    now = time.time()
    until = max(now + _SHORTEST_LIMIT_SECONDS, resets_at or now + _UNKNOWN_RESET_SECONDS)

    def edit(rows: list[CliAccount]) -> list[CliAccount]:
        """Save the limit on the account.

        Args:
            rows: The present accounts.

        Returns:
            The new accounts.
        """
        return [_with_limit(row, until, window) if row.id == account_id else row for row in rows]

    return _change(provider_id, edit)


def _with_limit(account: CliAccount, until: float, window: str | None) -> CliAccount:
    """Add a limit to an account; a later reset of the same limit stays.

    Args:
        account: The account.
        until: When the limit resets, in epoch seconds.
        window: The limit window of one model, or ``None`` for the whole account.

    Returns:
        The account with the limit.
    """
    if window is None:
        return replace(account, limited_until=max(account.limited_until, until))
    latest = max(account.window_limits.get(window, 0.0), until)
    return replace(account, window_limits={**account.window_limits, window: latest})


def clear_limit(provider_id: str, account_id: str) -> None:
    """Forget the saved limits of an account, as a sign-in or a reset made them out of date.

    Args:
        provider_id: The provider; a CLI with one account only has no saved limit.
        account_id: The account.
    """
    if provider_id not in VENDORS:
        return
    try:
        with _lock:
            account = find(provider_id, account_id)
            if account.limited_until or account.window_limits:
                _change(
                    provider_id,
                    lambda rows: [
                        replace(row, limited_until=0.0, window_limits={}) if row.id == account_id else row
                        for row in rows
                    ],
                )
    except (AccountError, OSError):
        # The sign-in or the reset itself worked, so its own answer still counts.
        logger.warning("The usage limit of a CLI account was not cleared.")


def _folder_path(provider_id: str, account_id: str) -> Path:
    """Name an added account's folder. The path always comes from the id, never from the file.

    Args:
        provider_id: The provider.
        account_id: The added account.

    Returns:
        The path, which may not exist.

    Raises:
        AccountError: ``removed`` for an id that Skynet did not make.
    """
    root = _root()
    if root is None or provider_id not in VENDORS or account_id == FIRST or not _valid_id(account_id):
        raise AccountError("removed")
    # A Windows folder name cannot have a colon, and the id of a registry agent has one.
    return root / provider_id.replace(":", "-") / account_id


def folder(provider_id: str, account_id: str) -> Path:
    """Return an added account's folder after a check that it is Skynet's own folder.

    Args:
        provider_id: The provider.
        account_id: The added account.

    Returns:
        The folder.

    Raises:
        AccountError: ``removed`` when the folder or one of Skynet's folders above it is missing or is a symlink.
    """
    path = _folder_path(provider_id, account_id)
    for part in (path.parent.parent, path.parent, path):
        try:
            mode = part.lstat().st_mode
        except OSError as error:
            raise AccountError("removed") from error
        # Windows says that a junction is a folder.
        if not stat.S_ISDIR(mode) or is_link(part):
            raise AccountError("removed")
    return path


def check_env_secrets(provider_id: str, retry: bool = False) -> None:
    """Read the CLI's variables in the user's password manager before Skynet itself starts the CLI. Blocking.

    Without such a variable, the CLI could use another sign-in, so a value that cannot be read stops the start.

    Args:
        provider_id: The provider.
        retry: Whether the user asks for the start, so a value that failed before is read again.

    Raises:
        AccountError: ``env_secret`` with the name of the variable.
    """
    try:
        cli_secrets.read(cli_settings.env_references(provider_id), retry)
    except cli_secrets.UnreadableSecretError as error:
        raise AccountError("env_secret", error.name) from None


def folder_env(provider_id: str, account_id: str) -> dict[str, str]:
    """Return the variables that point a CLI at an account's folder, and what else an added account sets.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The variables, or nothing for the first account: its folder is what the Mac app inherited.

    Raises:
        AccountError: ``removed`` when the folder is gone.
    """
    if account_id == FIRST:
        return {}
    path = folder(provider_id, account_id)
    if provider_id == DROID:
        droid_credentials.link_setup(path)
    return _folder_variables(provider_id, path)


def engine_folder_env(provider_id: str, account_id: str) -> dict[str, str]:
    """Return the same variables as :func:`folder_env`, for the chat engine.

    An engine in WSL has its own folder for the account in the Linux system, with its own sign-in. Nothing goes from
    one folder to the other.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The variables, or nothing for the first account.

    Raises:
        AccountError: ``removed``, or ``not_available`` when the Linux system does not give a private folder.
    """
    if account_id == FIRST or not wsl_engine.is_on():
        return folder_env(provider_id, account_id)
    name = _folder_path(provider_id, account_id).parent.name
    try:
        path = wsl_engine.make_account_folder(name, account_id)
    except OSError as error:
        raise AccountError("not_available") from error
    return _folder_variables(provider_id, PurePosixPath(path))


def _folder_variables(provider_id: str, path: PurePath) -> dict[str, str]:
    """Return the variables that an added account with this folder sets.

    Args:
        provider_id: The provider.
        path: The account's folder.

    Returns:
        The variables.
    """
    vendor = VENDORS[provider_id]
    inside = {name: str(path / part) for name, part in vendor.paths}
    return {vendor.folder_variable: str(path), **inside, **dict(vendor.fixed)}


def _first_env(provider_id: str) -> dict[str, str]:
    """Return the folder variables that the chats of the first account get.

    Args:
        provider_id: The provider.

    Returns:
        The variables that have a folder.
    """
    vendor = VENDORS[provider_id]
    if vendor.folder_variable in cli_settings.FOLDER_IDS:
        return cli_folder_env(vendor.folder_variable)
    # The app has no folder setting for the other CLIs, so their chats get only these two sources.
    chats = {**cli_env(), **cli_settings.known_env(provider_id)}
    return {name: chats[name] for name in vendor.variables if chats.get(name)}


def _chat_file(path: Path) -> dict[str, Any]:
    """Read one of the chat's files that say which account it uses.

    Args:
        path: The file.

    Returns:
        Its values; empty when there is no file.

    Raises:
        AccountError: ``chat_unreadable`` for a file that exists and cannot be read.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise AccountError("chat_unreadable") from error
    if not isinstance(data, dict):
        raise AccountError("chat_unreadable")
    return data


def _choices(chat_folder: Path) -> dict[str, str]:
    """Read which account each CLI uses in a chat.

    Args:
        chat_folder: The chat's folder.

    Returns:
        The account ids by provider id, :data:`_LOST` for a CLI whose choice was in a damaged file; and
        the picks for subagents by :data:`_PICK` and provider id.

    Raises:
        AccountError: ``chat_unreadable``.
    """
    data = _chat_file(chat_folder / CHOICE_FILE)
    if not all(isinstance(value, str) for value in data.values()):
        raise AccountError("chat_unreadable")
    return data


def _write_choices(choices: dict[str, str], chat_folder: Path) -> None:
    """Write a chat's choices through a temporary file.

    Args:
        choices: The account ids by provider id.
        chat_folder: The chat's folder.
    """
    chat_folder.mkdir(parents=True, exist_ok=True)
    path = chat_folder / CHOICE_FILE
    tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(choices), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def remember(provider_id: str, account_id: str, chat_folder: Path | None) -> None:
    """Keep the account of a chat, so a later change of the default does not move the chat.

    :func:`choose` gives an account for a chat with a damaged file only when the user picked it. The
    damaged file then stays under a new name, and the chat's other CLIs wait for a pick of their own.

    Args:
        provider_id: The provider.
        account_id: The account.
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.

    Raises:
        AccountError: ``chat_unreadable`` when a damaged file cannot be renamed.
    """
    if chat_folder is None or provider_id not in VENDORS:
        return
    choices: dict[str, str] = {}
    damaged = []
    try:
        choices = _choices(chat_folder)
    except AccountError:
        damaged.append(chat_folder / CHOICE_FILE)
    try:
        _chat_file(chat_folder / _SESSION_FILE)
    except AccountError:
        damaged.append(chat_folder / _SESSION_FILE)
    if not damaged and choices.get(provider_id) == account_id:
        return
    if damaged:
        choices = dict.fromkeys(VENDORS, _LOST) | choices
    for path in damaged:
        try:
            path.rename(path.with_name(f"{path.stem}.damaged-{uuid.uuid4().hex}.json"))
        except OSError as error:
            raise AccountError("chat_unreadable") from error
    _write_choices(choices | {provider_id: account_id}, chat_folder)


def keep_picks(picks: Mapping[str, str], chat_folder: Path) -> None:
    """Keep the accounts that the user's latest message picked for subagents, for the chat's scheduled runs.

    The picks replace those of the message before, so a message without picks takes them back.

    Args:
        picks: The account ids by provider id, as the message sent them.
        chat_folder: The chat's folder.

    Raises:
        AccountError: ``chat_unreadable`` when a damaged file cannot be renamed.
    """
    wanted = {f"{_PICK}{provider_id}": picks[provider_id] for provider_id in VENDORS if provider_id in picks}
    try:
        choices = _choices(chat_folder)
    except AccountError:
        # The file holds no pick that a run can read, so there is nothing to take back.
        if not wanted:
            return
        path = chat_folder / CHOICE_FILE
        try:
            path.rename(path.with_name(f"{path.stem}.damaged-{uuid.uuid4().hex}.json"))
        except OSError as error:
            raise AccountError("chat_unreadable") from error
        choices = dict.fromkeys(VENDORS, _LOST)
    kept = {key: value for key, value in choices.items() if not key.startswith(_PICK)} | wanted
    if kept != choices:
        _write_choices(kept, chat_folder)


def subagent_picks(chat_folder: Path) -> dict[str, str]:
    """Return the accounts of a scheduled run's subagents, as a message of the chat would send them.

    Args:
        chat_folder: The folder of the chat that holds the schedule.

    Returns:
        By provider id: the latest pick, else the account that the chat uses; ``""`` for one that cannot be
        read, which starts no subagent. A CLI with neither is absent and uses the default.
    """
    found: dict[str, str] = {}
    for provider_id in VENDORS:
        try:
            account_id = _choices(chat_folder).get(f"{_PICK}{provider_id}")
            if account_id is None:
                account_id = recorded(provider_id, chat_folder)
        except AccountError:
            account_id = _LOST
        if account_id is not None:
            found[provider_id] = account_id
    return found


def copy_choices(source: Path, target: Path) -> None:
    """Give a forked chat the accounts of its source chat.

    Args:
        source: The source chat's folder.
        target: The fork's folder.

    Raises:
        AccountError: ``chat_unreadable``, as the fork would start on another account.
    """
    choices = _choices(source)
    for provider_id in VENDORS:
        if provider_id not in choices and (account_id := recorded(provider_id, source)) is not None:
            choices[provider_id] = account_id
    if choices:
        _write_choices(choices, target)


def recorded(provider_id: str, chat_folder: Path | None) -> str | None:
    """Return the account id that a chat already uses, without a check that it still exists.

    Args:
        provider_id: The provider.
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.

    Returns:
        The id; the first account for a chat with a CLI session from before the accounts; else ``None``.

    Raises:
        AccountError: ``chat_unreadable`` when a damaged file held the answer.
    """
    if chat_folder is None:
        return None
    if (found := _choices(chat_folder).get(provider_id)) is not None:
        if found == _LOST:
            raise AccountError("chat_unreadable")
        return found
    return FIRST if _chat_file(chat_folder / _SESSION_FILE).get("provider") == provider_id else None


def choose(
    provider_id: str, requested: str | None = None, chat_folder: Path | None = None, *, subagent: bool = False
) -> CliAccount:
    """Decide the account of a turn, a subagent or a terminal tab.

    The user's pick wins, then the account the chat already uses, then the default. A missing
    account or a damaged file is an error and never becomes another account: the user must choose
    who pays.

    Args:
        provider_id: The CLI's chat provider.
        requested: The account the user picked for this message, or ``None``.
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.
        subagent: Whether a subagent starts; it may not use a paused account.

    Returns:
        The account; the first one for a CLI that has one account only.

    Raises:
        AccountError: ``removed``, ``unreadable``, ``chat_unreadable`` without a pick, or ``paused`` for a
            chat that does not use the paused account yet.
    """
    if provider_id not in VENDORS:
        return CliAccount(FIRST, provider_id, "", default=True)
    # The composer sends an empty pick for a CLI whose account it does not know. It refuses the CLI's own
    # turn itself, but it cannot see which CLI a subagent uses.
    if subagent and requested == "":
        raise AccountError("chat_unreadable")
    try:
        present = recorded(provider_id, chat_folder)
    except AccountError:
        if not requested:
            raise
        present = None
    wanted = requested or present
    if wanted is None:
        return next(account for account in accounts(provider_id) if account.default)
    account = find(provider_id, wanted)
    if account.paused and (subagent or wanted != present):
        raise AccountError("paused", account.label, account.id)
    return account


def is_leaving(provider_id: str, account_id: str) -> bool:
    """Tell whether the sign-out of an account runs now.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        ``True`` while no new CLI may use its login.
    """
    with _lock:
        return (provider_id, account_id) in _signing_out


def sign_in_generation(provider_id: str, account_id: str) -> int:
    """Return a number that changes with each sign-in and sign-out of an account.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The number.
    """
    with _lock:
        return _sign_ins[(provider_id, account_id)]


def read_sign_in(provider_id: str, account_id: str, read: Callable[[], _Answer]) -> tuple[_Answer, int]:
    """Ask a CLI about an account's sign-in, and ask once more when the sign-in changed meanwhile.

    The app checks an account as soon as its sign-in ends, which can be just before :func:`login_changed`.

    Args:
        provider_id: The provider.
        account_id: The account.
        read: Asks the CLI.

    Returns:
        The answer, and the :func:`sign_in_generation` from before the CLI gave it.
    """
    generation = sign_in_generation(provider_id, account_id)
    answer = read()
    # No new CLI may use the login while a sign-out runs.
    if sign_in_generation(provider_id, account_id) == generation or is_leaving(provider_id, account_id):
        return answer, generation
    generation = sign_in_generation(provider_id, account_id)
    return read(), generation


def login_changed(provider_id: str, account_id: str) -> None:
    """Tell each listener that the sign-in of an added account changes.

    Args:
        provider_id: The provider.
        account_id: The added account.
    """
    with _lock:
        _sign_ins[(provider_id, account_id)] += 1
    for listener in login_change_listeners:
        listener(provider_id, account_id)


def login_line(provider_id: str, account_id: str, binary: str) -> list[str]:
    """Return the vendor's sign-in command for an account, to run on the Mac.

    ``env`` sets the folder on the command itself, because the user's shell start-up files run
    after Skynet's environment and can set another folder or a token of another account. The first
    account gets the folder that its chats use: the inherited one, or none.

    Args:
        provider_id: The provider.
        account_id: The account.
        binary: The CLI's path.

    Returns:
        The command and its arguments.

    Raises:
        AccountError: ``removed`` or ``unreadable``; on Windows ``not_available``, as it has no ``env`` and the bare
            command could sign in to another account. :func:`login_command` works there.
    """
    env = _login_folder(provider_id, account_id)
    if IS_WINDOWS:
        raise AccountError("not_available")
    vendor = VENDORS[provider_id]
    # All ``-u`` options come first: ``env`` reads no option after a value.
    unset = [part for name in vendor.variables if name not in env for part in ("-u", name)]
    pairs = [f"{name}={value}" for name, value in env.items()]
    return ["/usr/bin/env", "-u", "CLAUDE_CODE_OAUTH_TOKEN", *unset, *pairs, binary, *vendor.login]


def login_command(
    provider_id: str, account_id: str, binary: str, env: Mapping[str, str]
) -> tuple[list[str], dict[str, str]]:
    """Return the vendor's sign-in command for an account, to start directly and not through a shell.

    It gives the same result as :func:`login_line`, but Python sets and removes the variables, as Windows has no ``env``.

    Args:
        provider_id: The provider.
        account_id: The account.
        binary: The CLI's path.
        env: The environment to start from.

    Returns:
        The command with its arguments, and its whole environment.

    Raises:
        AccountError: ``removed`` or ``unreadable``.
    """
    folder_values = _login_folder(provider_id, account_id)
    vendor = VENDORS[provider_id]
    # Windows does not see the case of a variable's name.
    dropped = {"CLAUDE_CODE_OAUTH_TOKEN", *vendor.variables}
    kept = {name: value for name, value in env.items() if name.upper() not in dropped}
    return [binary, *vendor.login], {**kept, **folder_values}


def _login_folder(provider_id: str, account_id: str) -> dict[str, str]:
    """Return the folder variables for the sign-in of an account.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        The variables, or nothing when the CLI uses its usual folder.

    Raises:
        AccountError: ``removed`` or ``unreadable``.
    """
    find(provider_id, account_id)
    return folder_env(provider_id, account_id) or _first_env(provider_id)


def windows_env() -> dict[str, str]:
    """Return the variables that a program on Windows needs, from this process's environment.

    Returns:
        The variables of ``_WINDOWS_ENV`` that are set.
    """
    return {name: value for name, value in os.environ.items() if name.upper() in _WINDOWS_ENV}


def run_on_windows(
    argv: list[str],
    env: dict[str, str],
    seconds: float,
    stdout: int = subprocess.DEVNULL,
    stderr: int = subprocess.DEVNULL,
) -> subprocess.CompletedProcess[str]:
    """Run a command with no console window, and end all that it started at the time limit.

    Args:
        argv: The command.
        env: Its environment.
        seconds: The time limit.
        stdout: ``subprocess.PIPE`` to keep the output.
        stderr: ``subprocess.PIPE`` to keep the error output.

    Returns:
        The exit code, and the outputs that were kept.

    Raises:
        subprocess.TimeoutExpired: When the command takes too long.
    """
    process = subprocess.Popen(
        argv,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        encoding="utf-8",
        errors="replace",
        **new_group_kwargs(),
    )
    try:
        output, errors = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        # npm installs a ``.cmd`` file, so the CLI is a child of ``cmd.exe`` and would continue without it.
        kill_tree(process)
        process.wait()
        raise
    return subprocess.CompletedProcess(argv, process.returncode, output, errors)


def _command(
    provider_id: str, account_id: str, args: tuple[str, ...], seconds: float, extra: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str] | None:
    """Run one of the vendor's account commands on an account's folder.

    Args:
        provider_id: The provider.
        account_id: The account.
        args: The command's arguments.
        seconds: The time limit.
        extra: More variables for this command.

    Returns:
        The ended command, or ``None`` when it could not run or took too long. Never log its output.

    Raises:
        AccountError: ``not_installed`` or ``removed``.
    """
    vendor = VENDORS[provider_id]
    binary = find_cli(vendor.binary)
    if binary is None:
        raise AccountError("not_installed")
    try:
        own = cli_settings.user_env(provider_id)
    except cli_secrets.UnreadableSecretError:
        return None
    env = {
        **(windows_env() if IS_WINDOWS else {}),
        **cli_env(),
        **own,
        **_first_env(provider_id),
        "PATH": search_path(),
        **folder_env(provider_id, account_id),
        **(extra or {}),
    }
    try:
        if IS_WINDOWS:
            return run_on_windows([binary, *args], env, seconds, subprocess.PIPE, subprocess.PIPE)
        return subprocess.run(
            [binary, *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def signed_in(provider_id: str, account_id: str) -> bool | None:
    """Ask the vendor's CLI whether an account is signed in.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        Whether it is signed in, or ``None`` when the CLI gave no answer.

    Raises:
        AccountError: ``not_installed`` or ``removed``.
    """
    find(provider_id, account_id)
    first_claude = account_id == FIRST and provider_id == "claude-code"
    if not (first_claude and claude_login_token(settings)):
        answer = own_sign_in(provider_id, account_id)
        # The user can sign in to Skynet while the CLI answers.
        if not (first_claude and claude_login_token(settings)):
            return answer
    # A chat on the first account uses the sign-in made in Skynet, not the Mac's own one.
    keep_email(provider_id, account_id, "")
    return True


def own_sign_in(provider_id: str, account_id: str) -> bool | None:
    """Ask the vendor's CLI whether an account's own folder is signed in, without a sign-in made in Skynet.

    The answer also updates the account's saved email: a signed-out account has none, and Claude Code
    prints the email of a signed-in one.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        Whether it is signed in, or ``None`` when the CLI gave no answer.

    Raises:
        AccountError: ``not_installed`` or ``removed``.
    """
    if provider_id in _BY_FILE or VENDORS[provider_id].backends:
        ask = _BY_FILE.get(provider_id) or partial(_any_backend, provider_id)
        answer, generation = read_sign_in(provider_id, account_id, lambda: ask(account_id))
        if answer is False:
            keep_email(provider_id, account_id, "", generation)
        return answer
    status, generation = read_sign_in(
        provider_id,
        account_id,
        lambda: _command(provider_id, account_id, VENDORS[provider_id].status, _STATUS_SECONDS),
    )
    answer = _answer(provider_id, account_id, status) if status is not None else None
    if answer is False:
        keep_email(provider_id, account_id, "", generation)
    elif answer and status is not None and provider_id == "claude-code":
        keep_email(provider_id, account_id, _printed_email(status.stdout), generation)
    return answer


def _antigravity_signed_in(account_id: str) -> bool | None:
    """Tell whether an Antigravity account is signed in, without a start of its CLI.

    Args:
        account_id: The account.

    Returns:
        Whether it is signed in, or ``None`` for a first account that nothing here can tell about.

    Raises:
        AccountError: ``removed``.
    """
    if account_id != FIRST:
        return antigravity_sign_in.signed_in(str(folder("antigravity", account_id)))
    if antigravity_sign_in.SIGN_IN.proven:
        return True
    if settings.local_state_dir and antigravity_sign_in.sign_in_method().kind == "oauth-personal":
        data = Path(settings.local_state_dir) / "chat-providers" / "antigravity" / antigravity_sign_in.DATA_FOLDER
        return True if antigravity_sign_in.token_file(data) else None
    return None


def _droid_signed_in(account_id: str) -> bool | None:
    """Tell whether a Droid account is signed in, without a start of its CLI.

    Args:
        account_id: The account.

    Returns:
        Whether it is signed in, or ``None`` for a first account with no sign-in, which can still work on a key.

    Raises:
        AccountError: ``removed``.
    """
    if account_id != FIRST:
        return droid_credentials.signed_in(folder(DROID, account_id))
    return droid_credentials.signed_in(Path.home()) or None


# The CLIs whose sign-in Skynet finds in their files, because they have no status command.
_BY_FILE: dict[str, Callable[[str], bool | None]] = {
    "antigravity": _antigravity_signed_in,
    DROID: _droid_signed_in,
}


def _any_backend(provider_id: str, account_id: str) -> bool | None:
    """Ask a CLI about each of its model providers, until one has a sign-in.

    Args:
        provider_id: The provider.
        account_id: The account.

    Returns:
        Whether the account has a sign-in, or ``None`` when no answer shows one and one answer does not tell.

    Raises:
        AccountError: ``not_installed`` or ``removed``.
    """
    vendor = VENDORS[provider_id]
    answers: list[bool | None] = []
    for _, chosen in vendor.backends:
        status = _command(provider_id, account_id, vendor.status, _STATUS_SECONDS, chosen)
        # A CLI that hangs once would hang for each provider.
        if status is None:
            return None
        answer = _answer(provider_id, account_id, status)
        if answer:
            return True
        answers.append(answer)
    return None if None in answers else False


def _answer(provider_id: str, account_id: str, status: subprocess.CompletedProcess[str]) -> bool | None:
    """Read whether an account is signed in from the vendor's status command.

    Args:
        provider_id: The provider.
        account_id: The account.
        status: The ended command.

    Returns:
        Whether it is signed in, or ``None`` when the command does not tell.
    """
    read = VENDORS[provider_id].stored
    if read is None:
        # Both CLIs answer 1 when signed out. Another code is a failure, such as an old CLI without the command.
        return {0: True, 1: False}.get(status.returncode)
    stored = read(status)
    if stored is None:
        return None
    # The first account also works on a key of the user's own settings or on a free model, with no stored sign-in.
    return bool(stored) or (None if account_id == FIRST else False)


def _log_out(provider_id: str, account_id: str) -> None:
    """Run the vendor's sign-out on an account's folder, once for each sign-in that the account keeps.

    Args:
        provider_id: The provider.
        account_id: The account.

    Raises:
        AccountError: ``not_installed`` or ``removed``.
    """
    if provider_id == "antigravity":
        path = folder(provider_id, account_id)
        antigravity_sign_in.forget_token(path / antigravity_sign_in.DATA_FOLDER)
        antigravity_sign_in.sign_in(str(path)).lost(signed_out=True)
        return
    if provider_id == DROID:
        droid_credentials.forget(folder(provider_id, account_id))
        return
    vendor = VENDORS[provider_id]
    stored: list[tuple[str, ...]] | None = [()]
    if vendor.backends:
        # Its logout also succeeds with no sign-in, so an answer that does not tell leaves none behind.
        stored = [(name,) for name, _ in vendor.backends]
    elif vendor.stored is not None:
        status = _command(provider_id, account_id, vendor.status, _STATUS_SECONDS)
        stored = vendor.stored(status) if status is not None else None
    for sign_in in stored or ():
        _command(provider_id, account_id, (*vendor.logout, *sign_in), _LOGOUT_SECONDS)


def _printed_email(output: str | None) -> str:
    """Read the email in the JSON that ``claude auth status`` prints.

    Args:
        output: The command's output.

    Returns:
        The email, or an empty string when there is none, as for an API key. Output that is not a JSON
        object also gives an empty string. The caller saves it, which clears the account's saved email.
    """
    try:
        printed = json.loads(output or "")
    except ValueError:
        return ""
    email = printed.get("email") if isinstance(printed, dict) else None
    return email if isinstance(email, str) else ""


async def _stop_kept(provider_id: str, env: dict[str, str]) -> None:
    """Stop the CLIs that still run for one account after their reply.

    Args:
        provider_id: The provider.
        env: The account's folder variables; the first of them names the account.
    """
    await kept_clis.stop_provider(provider_id, kept_clis.account_folder(provider_id, env))


def _nothing_stored(provider_id: str) -> bool:
    """Tell whether the CLI's own account keeps no sign-in. A check of the account cannot say this.

    :func:`signed_in` gives ``None`` for that account with nothing stored, because it can still work on a key.

    Args:
        provider_id: A CLI whose status command tells the stored sign-ins.

    Returns:
        Whether each status answer says that nothing is stored.

    Raises:
        AccountError: ``not_installed``.
    """
    vendor = VENDORS[provider_id]
    for chosen in [chosen for _, chosen in vendor.backends] or [{}]:
        status = _command(provider_id, FIRST, vendor.status, _STATUS_SECONDS, chosen)
        if status is None or vendor.stored is None or vendor.stored(status) != []:
            return False
    return True


async def sign_out(provider_id: str, account_id: str, *, own: bool = False) -> None:
    """Sign an added account out with the vendor's own command, and stop the CLIs that hold its login.

    Args:
        provider_id: The provider.
        account_id: The added account.
        own: Also sign out the CLI's own account, for a CLI whose status command tells the stored sign-ins.

    Raises:
        AccountError: ``first_account``, ``removed``, ``not_installed``, or ``logout_failed`` when the CLI
            does not say that the account is signed out.
    """
    account = find(provider_id, account_id)
    if account_id == FIRST and not own:
        raise AccountError("first_account", account.label)
    env = folder_env(provider_id, account_id)
    with _lock:
        _signing_out.add((provider_id, account_id))
    # A CLI that reads the limits now could write a renewed login after the sign-out.
    login_changed(provider_id, account_id)
    try:
        if provider_id in _BY_FILE:
            # A chat's CLI that still runs could write its token file again.
            await _stop_kept(provider_id, env)
        await asyncio.to_thread(_log_out, provider_id, account_id)
        if account_id == FIRST:
            gone = await asyncio.to_thread(_nothing_stored, provider_id)
        else:
            gone = await asyncio.to_thread(signed_in, provider_id, account_id) is False
        if not gone:
            raise AccountError("logout_failed", account.label)
    finally:
        with _lock:
            _signing_out.discard((provider_id, account_id))
        login_changed(provider_id, account_id)
        await _stop_kept(provider_id, env)


def account_env(provider_id: str, requested: str | None = None, chat_folder: Path | None = None) -> dict[str, str]:
    """Return the variables of the account that :func:`choose` gives.

    Args:
        provider_id: The provider.
        requested: The account the user picked, or ``None``.
        chat_folder: The chat's folder, or ``None`` for a draft or for work that belongs to no chat.

    Returns:
        The variables, or nothing for the first account.

    Raises:
        AccountError: What :func:`choose` raises. An empty answer would mean the first account.
    """
    return folder_env(provider_id, choose(provider_id, requested, chat_folder).id)


def listing_env(provider_id: str, account: str | None) -> dict[str, str]:
    """Return the variables of the account that the model menu lists for.

    Args:
        provider_id: The provider.
        account: The chat's account, or ``None`` for the default.

    Returns:
        The variables, or nothing for the first account.

    Raises:
        AccountError: When the default cannot be used either.
    """
    if account:
        try:
            # No pause check: a chat keeps an account that the user paused later.
            return folder_env(provider_id, find(provider_id, account).id)
        except AccountError:
            # With no rows the menu would move the chat's pick to another CLI. The list sends no
            # chat text, and the turn itself still refuses the account.
            pass
    return account_env(provider_id)


def chat_env(chat_folder: Path | None, requested: Mapping[str, str | None] | None = None) -> dict[str, str]:
    """Return the folder variables of a chat's accounts, for its terminal tabs.

    Args:
        chat_folder: The chat's folder, or ``None`` for a draft.
        requested: The accounts that the user picked, by provider id.

    Returns:
        The variables for each CLI on an added account, but none for OpenCode and Antigravity.

    Raises:
        AccountError: What :func:`choose` raises, when the account of one CLI cannot be used.
    """
    env: dict[str, str] = {}
    for provider_id in VENDORS:
        # Every program in the terminal reads OpenCode's XDG variables, so each would lose its own data there.
        # The Gemini CLI reads Antigravity's ``GEMINI_HOME`` too.
        if VENDORS[provider_id].paths or provider_id == "antigravity":
            continue
        env |= account_env(provider_id, (requested or {}).get(provider_id), chat_folder)
    return env


def added_folders(provider_id: str) -> list[Path]:
    """List the folders of a provider's added accounts, for the token counts.

    Args:
        provider_id: The provider.

    Returns:
        The folders that exist; none when the list cannot be read, so the first account still counts.
    """
    try:
        listed = accounts(provider_id)
    except AccountError as error:
        logger.warning("Added %s accounts are not in the token counts: %s", provider_id, error.reason)
        return []
    found = []
    for account in listed:
        if account.id != FIRST:
            try:
                found.append(folder(provider_id, account.id))
            except AccountError:
                continue
    return found
