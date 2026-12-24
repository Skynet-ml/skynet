"""The slash commands of the host CLIs, as each CLI itself reports them.

A CLI adapter supplies a list in two ways: its factory's optional ``list_commands`` hook starts a throwaway CLI
with no model turn, and a chat's own CLI reports its list while it runs (:func:`remember`). A list belongs to
one CLI, account and folder, because a project adds its own commands.

The throwaway CLI never gets the chat's folder: a CLI can run the plugins, hooks and MCP servers of its folder,
and the user has not sent a message there yet. The project's files are read as data instead.

Like the model list, a list goes stale when Skynet updates the CLI: ``kept_clis.login_count`` changes with each
update and sign-out, and the program file changes too.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from core.local import cli_busy
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import ProviderFactory
from core.local.claude_code import find_cli
from core.local.project_commands import read_project_commands

logger = logging.getLogger(__name__)

# Names and descriptions come from files of the open repository, so each size has a limit.
MAX_COMMANDS = 500
_MAX_NAME = 100
_MAX_DESCRIPTION = 300
_MAX_HINT = 120
_MAX_ALIASES = 8
# A new command file, or an update outside Skynet that leaves the program file as it was, shows after this time.
_FRESH_SECONDS = 300.0
_RETRY_SECONDS = 60.0
_READ_TIMEOUT_SECONDS = 20.0
_MAX_LISTS = 64

Stamp = tuple[Any, ...]
Known = Literal["command", "text", "unknown"]
_Key = tuple[str, str, str]


@dataclass(frozen=True)
class CliCommand:
    """One command as the CLI names it, without the slash.

    Attributes:
        name: The name, which can hold ``:`` or ``/``.
        description: The CLI's own text for it.
        hint: What to write after the name.
        aliases: Other names that run it.
    """

    name: str
    description: str = ""
    hint: str = ""
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class CliHook:
    """One hook that a CLI has for a folder, as text to show.

    Attributes:
        event: The event that starts it, as the CLI names it.
        matcher: What the event must match, or an empty text for all.
        runs: The command, the MCP tool or the kind of the hook.
        source: The file that sets it.
        enabled: Whether the CLI runs it.
    """

    event: str
    matcher: str
    runs: str
    source: str
    enabled: bool


@dataclass
class _Listed:
    """The last good list of one key, and when the CLI gave it."""

    commands: tuple[CliCommand, ...]
    stamp: Stamp
    read_at: float


_lists: OrderedDict[_Key, _Listed] = OrderedDict()
_failed: dict[_Key, tuple[Stamp, float]] = {}
_reads: dict[_Key, asyncio.Task[None]] = {}


def _text(value: object, limit: int) -> str:
    """Make one line of plain text from a CLI's value.

    Args:
        value: The value; anything but a string gives an empty text.
        limit: The largest length.

    Returns:
        The text without control, bidirectional and other invisible characters.
    """
    if not isinstance(value, str):
        return ""
    # The cut comes first too, so a huge text costs nothing.
    kept = (
        " " if char.isspace() else char
        for char in value[: limit * 4]
        if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    line = " ".join("".join(kept).split())
    return line if len(line) <= limit else f"{line[: limit - 1].rstrip()}…"


def _name(value: object) -> str:
    """Return a command name that a user can type, or an empty text.

    Args:
        value: The CLI's name, with or without the slash.

    Returns:
        The name as the CLI knows it. A name with a hidden character is left out, not repaired, because the CLI
        would not know the repaired one.
    """
    name = value.removeprefix("/") if isinstance(value, str) else ""
    return name if 0 < len(name) <= _MAX_NAME and name.isprintable() and " " not in name else ""


def clean(rows: Iterable[object]) -> list[CliCommand]:
    """Turn a CLI's command rows into safe commands.

    Args:
        rows: ``{name, description, hint, aliases}`` rows; other rows are left out.

    Returns:
        The commands in the CLI's order, each name once without regard to case, at most ``MAX_COMMANDS``.
    """
    found: list[CliCommand] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        name = _name(row.get("name"))
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        listed = row.get("aliases")
        aliases = [_name(alias) for alias in listed[:_MAX_ALIASES]] if isinstance(listed, (list, tuple)) else []
        found.append(
            CliCommand(
                name,
                _text(row.get("description"), _MAX_DESCRIPTION),
                _text(row.get("hint"), _MAX_HINT),
                tuple(alias for alias in aliases if alias),
            )
        )
        if len(found) == MAX_COMMANDS:
            break
    return found


def clean_hooks(rows: Iterable[object]) -> list[CliHook]:
    """Turn a CLI's hook rows into hooks to show; nothing here runs one.

    Args:
        rows: ``{event, matcher, runs, source, enabled}`` rows; other rows are left out.

    Returns:
        The hooks in the CLI's order, at most ``MAX_COMMANDS``.
    """
    found = [
        CliHook(
            _text(row.get("event"), _MAX_NAME),
            _text(row.get("matcher"), _MAX_HINT),
            _text(row.get("runs"), _MAX_DESCRIPTION),
            _text(row.get("source"), _MAX_DESCRIPTION),
            row.get("enabled") is not False,
        )
        for row in rows
        if isinstance(row, Mapping)
    ]
    return found[:MAX_COMMANDS]


def split_command(text: str) -> tuple[str, str] | None:
    """Split a typed message into its command and the text after it.

    Args:
        text: The message.

    Returns:
        The first word without its slash, and the rest without its outer spaces; ``None`` for other text.
    """
    if not text.startswith("/") or text[1:2].isspace() or len(text) == 1:
        return None
    word, *rest = text.split(maxsplit=1)
    return word[1:], rest[0].strip() if rest else ""


def command_word(text: str) -> str:
    """Return the name of a typed command for a message to the user.

    Args:
        text: The message that starts with the command.

    Returns:
        The name without its slash, as safe text.
    """
    return _text(text.split(maxsplit=1)[0][1:], _MAX_NAME)


def find_command(commands: Iterable[CliCommand], name: str) -> CliCommand | None:
    """Find a command by its name or an alias.

    Args:
        commands: The CLI's commands.
        name: The typed name.

    Returns:
        The command: the exact name first, then the same letters in another case.
    """
    rows = list(commands)
    for same in (str, str.lower):
        for command in rows:
            if same(name) in {same(known) for known in (command.name, *command.aliases)}:
                return command
    return None


def known_name(command: CliCommand, typed: str) -> str:
    """Return the name to send for a typed one, because a CLI can tell upper and lower case apart.

    Args:
        command: The command that :func:`find_command` gave.
        typed: The typed name.

    Returns:
        The typed name when the CLI has it in this form, else the CLI's name.
    """
    return typed if typed in (command.name, *command.aliases) else command.name


def is_path(name: str) -> bool:
    """Tell whether a first word that is no command is a file path, so the message is plain text.

    Args:
        name: The first word without its slash.

    Returns:
        Whether it holds another slash.
    """
    return "/" in name


def resolve_command(commands: Iterable[CliCommand], prompt: str) -> tuple[str, Known]:
    """Check a message that can start with a command against the CLI's own list.

    Args:
        commands: The CLI's commands.
        prompt: The message.

    Returns:
        The text to send, with the name as the CLI writes it. Then ``command``, ``text`` for a message without a
        command, or ``unknown`` for a command that the CLI does not have, which must not go out: the CLI would
        send it to the model as a paid message.
    """
    typed = split_command(prompt)
    if typed is None:
        return prompt, "text"
    name = typed[0]
    found = find_command(commands, name)
    if found is None:
        return prompt, "text" if is_path(name) else "unknown"
    known = known_name(found, name)
    # An agent that lists `$name` reads the skill in that form (T3 ``probe.ts``).
    return f"{'' if known.startswith('$') else '/'}{known}{prompt[len(name) + 1 :]}", "command"


def acp_command_rows(update: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """Read an ACP ``available_commands_update`` as command rows.

    Args:
        update: The update.

    Returns:
        One row per command, with the agent's text as it is.
    """
    listed = update.get("availableCommands")
    rows = [command for command in listed if isinstance(command, dict)] if isinstance(listed, list) else []
    return tuple(
        {
            "name": command.get("name"),
            "description": command.get("description"),
            "hint": command["input"].get("hint") if isinstance(command.get("input"), dict) else None,
        }
        for command in rows
    )


class LiveCommands:
    """The list that a running ACP agent sends, which can come some time after its session opened."""

    def __init__(self) -> None:
        """Start with no list."""
        self.rows: list[CliCommand] = []
        self._changed = asyncio.Event()

    def take(self, rows: Iterable[object]) -> None:
        """Keep a new list in place of the old one.

        Args:
            rows: The agent's command rows.
        """
        self.rows = clean(rows)
        self._changed.set()

    async def wait(self, seconds: float, name: str = "") -> list[CliCommand]:
        """Wait until the agent sent a list.

        Args:
            seconds: The longest wait.
            name: The command that the list must have, or ``""`` for any list.

        Returns:
            The present list, which can be empty or without the command after the wait.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not (find_command(self.rows, name) if name else self.rows):
                    self._changed.clear()
                    await self._changed.wait()
        return self.rows

    async def resolve(self, prompt: str, seconds: float) -> tuple[str, Known | Literal["unlisted"]]:
        """Check a message that can start with a command against the agent's own list.

        Args:
            prompt: The message.
            seconds: The longest wait for the list.

        Returns:
            As :func:`resolve_command`, or ``unlisted`` when the agent gave no list to check.
        """
        typed = split_command(prompt)
        if typed is not None:
            await self.wait(0 if is_path(typed[0]) else seconds, typed[0])
        text, known = resolve_command(self.rows, prompt)
        return text, "unlisted" if known == "unknown" and not self.rows else known


def version_stamp(provider: ProviderFactory, account: str = "") -> Stamp:
    """Return what changes when the CLI has another version or sign-in.

    Args:
        provider: The provider.
        account: The added account's folder, or ``""`` for the first account.

    Returns:
        A value to compare. A live CLI takes it before its start, so a CLI of an old version never supplies the
        list after an update.
    """
    count = kept_clis.login_count(provider.provider_id, account)
    versions = getattr(provider, "installed_versions", None)
    if versions is not None:
        return (count, *sorted(versions()))
    path = find_cli(provider.binary)
    if path is None:
        return (count,)
    real = os.path.realpath(path)
    try:
        stat = Path(real).stat()
    except OSError:
        return (count, real)
    # A package manager can give each version the same modification time, but not the same change time.
    return (count, real, stat.st_mtime_ns, stat.st_ctime_ns)


def _key(provider_id: str, account: str, folder: Path | None) -> _Key:
    """Name one list.

    Args:
        provider_id: The provider.
        account: The added account's folder, or ``""``.
        folder: The chat's folder, or ``None`` for the commands that every folder has.

    Returns:
        The key.
    """
    return provider_id, account, os.path.realpath(folder) if folder else ""


def _store(key: _Key, commands: Iterable[CliCommand], stamp: Stamp) -> None:
    """Keep a list as the last good one and forget the oldest above the limit.

    Args:
        key: The list's key.
        commands: The commands.
        stamp: The version that gave them.
    """
    _lists[key] = _Listed(tuple(commands), stamp, time.monotonic())
    _lists.move_to_end(key)
    _failed.pop(key, None)
    while len(_lists) > _MAX_LISTS:
        _lists.popitem(last=False)


def remember(
    provider: ProviderFactory, account: str, folder: Path | None, commands: Iterable[CliCommand], stamp: Stamp
) -> None:
    """Keep the list that a chat's running CLI reported.

    Args:
        provider: The provider.
        account: The added account's folder, or ``""``.
        folder: The CLI's folder, or ``None`` for a neutral one.
        commands: The commands.
        stamp: :func:`version_stamp` from before the CLI's start.
    """
    if stamp == version_stamp(provider, account):
        _store(_key(provider.provider_id, account, folder), commands, stamp)


async def _read(provider: ProviderFactory, key: _Key, env: Mapping[str, str]) -> None:
    """Ask a throwaway CLI for its commands and keep a good answer.

    Args:
        provider: A provider with the ``list_commands`` hook.
        key: The key of the list that every folder has.
        env: The account's folder variable.
    """
    stamp = await asyncio.to_thread(version_stamp, provider, key[1])
    try:
        commands = await asyncio.wait_for(provider.list_commands(env), _READ_TIMEOUT_SECONDS)  # ty: ignore[missing-attribute]
    except Exception:
        logger.warning("The %s command list failed", provider.provider_id, exc_info=True)
        commands = None
    # An update during the read can answer with either version, so that answer does not count.
    if commands is None or stamp != await asyncio.to_thread(version_stamp, provider, key[1]):
        _failed[key] = (stamp, time.monotonic())
        return
    _store(key, commands, stamp)


async def listing(provider: ProviderFactory, folder: Path | None, env: Mapping[str, str]) -> list[dict[str, Any]]:
    """Return a CLI's commands for a chat, and start no model turn for them.

    Args:
        provider: The provider.
        folder: The chat's folder, or ``None``.
        env: The account's folder variable, or nothing for the first account.

    Returns:
        ``{name, description, hint, aliases}`` rows: what the CLI reported in this folder, then what it has in
        every folder, then the project's files. After a failed read, and while the CLI updates, the CLI's part is
        the last good one. A provider without ``list_commands`` has only what a chat's CLI reported.
    """
    account = kept_clis.account_folder(provider.provider_id, env)
    key = _key(provider.provider_id, account, None)
    stamp = await asyncio.to_thread(version_stamp, provider, account)
    if getattr(provider, "list_commands", None) is not None and not cli_busy.is_updating(provider.provider_id):
        now = time.monotonic()
        neutral = _lists.get(key)
        failed = _failed.get(key)
        fresh = neutral is not None and neutral.stamp == stamp and now - neutral.read_at < _FRESH_SECONDS
        waits = failed is not None and failed[0] == stamp and now - failed[1] < _RETRY_SECONDS
        if not fresh and not waits:
            task = _reads.get(key)
            if task is None:
                task = _reads[key] = asyncio.create_task(_read(provider, key, env))
                task.add_done_callback(lambda _: _reads.pop(key, None))
            # The page can drop its request; the next one still gets the answer.
            await asyncio.shield(task)
    keys = [_key(provider.provider_id, account, folder), key] if folder else [key]
    known = [_lists[one] for one in keys if one in _lists]
    # A list of the old version counts only while the new version gave none.
    current = [listed for listed in known if listed.stamp == stamp] or known[:1]
    rows = [{**asdict(command), "aliases": list(command.aliases)} for listed in current for command in listed.commands]
    if folder:
        try:
            rows += await asyncio.to_thread(read_project_commands, provider.provider_id, folder)
        except Exception:
            # Whatever a project holds, the CLI's own commands stay.
            logger.warning("The project's %s commands cannot be read", provider.provider_id, exc_info=True)
    return [{**asdict(command), "aliases": list(command.aliases)} for command in clean(rows)]


async def hook_listing(provider: ProviderFactory, folder: Path, env: Mapping[str, str]) -> list[dict[str, Any]] | None:
    """Return the hooks that a CLI has for a chat's folder, and start none of them.

    Args:
        provider: The provider.
        folder: The chat's folder.
        env: The account's folder variable, or nothing for the first account.

    Returns:
        ``{event, matcher, runs, source, enabled}`` rows, or ``None`` when the CLI cannot list them now.
    """
    if getattr(provider, "list_hooks", None) is None or cli_busy.is_updating(provider.provider_id):
        return None
    try:
        hooks = await asyncio.wait_for(provider.list_hooks(folder, env), _READ_TIMEOUT_SECONDS)  # ty: ignore[missing-attribute]
    except Exception:
        logger.warning("The %s hook list failed", provider.provider_id, exc_info=True)
        return None
    return [asdict(hook) for hook in hooks]
