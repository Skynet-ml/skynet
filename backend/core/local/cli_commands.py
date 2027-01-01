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
from collections.abc import AsyncGenerator, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path, PurePath
from typing import Any, Literal

from core.local import cli_accounts, cli_busy
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import LIST_READ_SECONDS, ProviderFactory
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
Known = Literal["command", "text"]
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
    """The last good list of one key, when the CLI gave it, and whether it had all its commands by then."""

    commands: tuple[CliCommand, ...]
    stamp: Stamp
    read_at: float
    full: bool


_lists: OrderedDict[_Key, _Listed] = OrderedDict()
_failed: dict[_Key, tuple[Stamp, float]] = {}
# Each read that runs, with the event of its first rows or its end.
_reads: dict[_Key, tuple[asyncio.Task[None], asyncio.Event]] = {}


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

    A CLI can name a command by its subfolder, as ``/git/commit``. So a second slash alone does not make a path:
    the first folder must also be at the root of this computer, as in ``/tmp/a.txt`` or ``/Users/me``.

    Args:
        name: The first word without its slash.

    Returns:
        Whether it is a path.
    """
    first, slash, _ = name.partition("/")
    return bool(slash) and os.path.lexists(f"/{first}")


def resolve_command(commands: Iterable[CliCommand], prompt: str) -> tuple[str, Known]:
    """Check a message that can start with a command against the CLI's own list.

    Args:
        commands: The CLI's commands.
        prompt: The message.

    Returns:
        The text to send, with the name as the CLI writes it, and ``command``. Any other message is ``text`` and
        goes out as it is: the CLI itself decides what an unlisted ``/word`` means.
    """
    typed = split_command(prompt)
    if typed is None:
        return prompt, "text"
    name = typed[0]
    found = find_command(commands, name)
    if found is None:
        return prompt, "text"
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
        self._stopped = False

    def take(self, rows: Iterable[object]) -> None:
        """Keep a new list in place of the old one.

        Args:
            rows: The agent's command rows.
        """
        self.rows = clean(rows)
        self._changed.set()

    def stop(self) -> None:
        """End each wait for a list at once, because the user stopped the turn."""
        self._stopped = True
        self._changed.set()

    async def wait(self, seconds: float, name: str = "") -> list[CliCommand]:
        """Wait until the agent sent a list or the user stopped the turn.

        Args:
            seconds: The longest wait.
            name: The command that the list must have, or ``""`` for any list.

        Returns:
            The present list, which can be empty or without the command after the wait.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not (self._stopped or (find_command(self.rows, name) if name else self.rows)):
                    self._changed.clear()
                    await self._changed.wait()
        return self.rows

    async def follow(self, quiet: float, longest: float) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Give each list of the agent, because it can send a longer one when its MCP servers connect.

        ACP has no sign that a list is full, so a quiet time stands for it.

        Args:
            quiet: The longest wait for the first list, and for another one after each list.
            longest: The longest time after the first list.

        Yields:
            The commands so far, and whether the list counts as full.
        """
        clock = asyncio.get_running_loop().time
        await self.wait(quiet)
        end = clock() + longest
        while self.rows:
            self._changed.clear()
            yield self.rows, False
            try:
                await asyncio.wait_for(self._changed.wait(), max(0.0, min(quiet, end - clock())))
            except TimeoutError:
                yield self.rows, True
                return

    async def resolve(self, prompt: str, seconds: float) -> tuple[str, Known | Literal["unlisted"]]:
        """Check a message that can start with a command against the agent's own list.

        Args:
            prompt: The message.
            seconds: The longest wait for the list.

        Returns:
            As :func:`resolve_command`, or ``unlisted`` when the agent gave no list to check.
        """
        typed = split_command(prompt)
        if typed is None:
            return prompt, "text"
        path = is_path(typed[0])
        # A path is not in any list, so it waits for the first list only.
        await self.wait(seconds, "" if path else typed[0])
        if not self.rows and not path:
            return prompt, "unlisted"
        return resolve_command(self.rows, prompt)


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


def _store(key: _Key, commands: Iterable[CliCommand], stamp: Stamp, full: bool = True) -> None:
    """Keep a list as the last good one and forget the oldest above the limit.

    Args:
        key: The list's key.
        commands: The commands.
        stamp: The version that gave them.
        full: Whether the CLI loaded all its commands. A part never replaces a list that has more.
    """
    rows = tuple(commands)
    old = _lists.get(key)
    if not full and old is not None and not {row.name for row in old.commands} <= {row.name for row in rows}:
        return
    _lists[key] = _Listed(rows, stamp, time.monotonic(), full)
    _lists.move_to_end(key)
    _failed.pop(key, None)
    while len(_lists) > _MAX_LISTS:
        _lists.popitem(last=False)


def remember(
    provider: ProviderFactory,
    account: str,
    folder: Path | None,
    commands: Iterable[CliCommand],
    stamp: Stamp,
    full: bool = True,
) -> None:
    """Keep the list that a chat's running CLI reported.

    Args:
        provider: The provider.
        account: The added account's folder, or ``""``.
        folder: The CLI's folder, or ``None`` for a neutral one.
        commands: The commands.
        stamp: :func:`version_stamp` from before the CLI's start.
        full: Whether the CLI loaded all its commands.
    """
    if stamp == version_stamp(provider, account):
        _store(_key(provider.provider_id, account, folder), commands, stamp, full)


async def _answers(provider: ProviderFactory, env: Mapping[str, str]) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
    """Start a throwaway CLI and give its command lists.

    Args:
        provider: A provider with the ``list_commands`` hook, which returns one list or a stream of growing ones.
        env: The account's folder variable.

    Yields:
        The commands so far, and whether the list is full.
    """
    answer = provider.list_commands(env)  # ty: ignore[missing-attribute]
    if not isinstance(answer, AsyncGenerator):
        commands = await asyncio.wait_for(answer, _READ_TIMEOUT_SECONDS)
        if commands is not None:
            yield commands, True
        return
    first = True
    # The end of the stream stops the CLI, also after a timeout. A CLI that loads its commands bit by bit gives them
    # as it goes, so nobody waits for this limit.
    async with asyncio.timeout(LIST_READ_SECONDS) as limit, contextlib.aclosing(answer):
        async for listed in answer:
            if first:
                # A CLI that starts slowly has the whole time for the lists after its first one.
                limit.reschedule(asyncio.get_running_loop().time() + LIST_READ_SECONDS)
                first = False
            yield listed


async def _read(provider: ProviderFactory, key: _Key, env: Mapping[str, str], known: asyncio.Event) -> None:
    """Ask a throwaway CLI for its commands and keep each good answer.

    Args:
        provider: A provider with the ``list_commands`` hook.
        key: The key of the list that every folder has.
        env: The account's folder variable.
        known: Set after the first rows.
    """
    stamp = await asyncio.to_thread(version_stamp, provider, key[1])
    full = False
    try:
        await asyncio.to_thread(cli_accounts.check_env_secrets, provider.provider_id)
        async with contextlib.aclosing(_answers(provider, env)) as answers:
            async for commands, whole in answers:
                # An update during the read can answer with either version, so that answer does not count.
                if stamp != await asyncio.to_thread(version_stamp, provider, key[1]):
                    full = False
                    break
                _store(key, commands, stamp, whole)
                full = whole
                known.set()
    except Exception:
        logger.warning("The %s command list failed", provider.provider_id, exc_info=True)
    if not full:
        _failed[key] = (stamp, time.monotonic())


def _is_fresh(key: _Key, stamp: Stamp) -> bool:
    """Tell whether a list needs no new read.

    Args:
        key: The list's key.
        stamp: The present version.

    Returns:
        Whether the present version gave the full list a short time ago.
    """
    listed = _lists.get(key)
    return (
        listed is not None
        and listed.full
        and listed.stamp == stamp
        and time.monotonic() - listed.read_at < _FRESH_SECONDS
    )


async def listing(
    provider: ProviderFactory, folder: Path | None, env: Mapping[str, str]
) -> tuple[list[dict[str, Any]], bool]:
    """Return a CLI's commands for a chat, and start no model turn for them.

    Args:
        provider: The provider.
        folder: The chat's folder, or ``None``.
        env: The account's folder variable, or nothing for the first account.

    Returns:
        ``{name, description, hint, aliases}`` rows: what the CLI reported in this folder, then what it has in
        every folder, then the project's files. After a failed read, and while the CLI updates, the CLI's part is
        the last good one. A provider without ``list_commands`` has only what a chat's CLI reported.
        Then whether a read still runs that can bring more rows, so the caller asks again soon.
    """
    account = kept_clis.account_folder(provider.provider_id, env)
    key = _key(provider.provider_id, account, None)
    stamp = await asyncio.to_thread(version_stamp, provider, account)
    if getattr(provider, "list_commands", None) is not None and not cli_busy.is_updating(provider.provider_id):
        failed = _failed.get(key)
        waits = failed is not None and failed[0] == stamp and time.monotonic() - failed[1] < _RETRY_SECONDS
        if not _is_fresh(key, stamp) and not waits:
            if key not in _reads:
                known = asyncio.Event()
                task = asyncio.create_task(_read(provider, key, env, known))
                _reads[key] = task, known

                def end(_task: asyncio.Task[None]) -> None:
                    """Forget the read, and wake who still waits for rows.

                    Args:
                        _task: The read.
                    """
                    _reads.pop(key, None)
                    known.set()

                task.add_done_callback(end)
            listed = _lists.get(key)
            if listed is None or listed.stamp != stamp:
                # The page can drop its request; the read goes on, and the next request gets the answer.
                await _reads[key][1].wait()
    more = key in _reads and not _is_fresh(key, stamp)
    keys = [_key(provider.provider_id, account, folder), key] if folder else [key]
    found = [_lists[one] for one in keys if one in _lists]
    # A list of the old version counts only while the new version gave none.
    current = [listed for listed in found if listed.stamp == stamp] or found[:1]
    rows = [{**asdict(command), "aliases": list(command.aliases)} for listed in current for command in listed.commands]
    if folder:
        try:
            rows += await asyncio.to_thread(read_project_commands, provider.provider_id, folder)
        except Exception:
            # Whatever a project holds, the CLI's own commands stay.
            logger.warning("The project's %s commands cannot be read", provider.provider_id, exc_info=True)
    return [{**asdict(command), "aliases": list(command.aliases)} for command in clean(rows)], more


async def hook_listing(
    provider: ProviderFactory, folder: PurePath, env: Mapping[str, str]
) -> list[dict[str, Any]] | None:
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
        await asyncio.to_thread(cli_accounts.check_env_secrets, provider.provider_id)
        hooks = await asyncio.wait_for(provider.list_hooks(folder, env), _READ_TIMEOUT_SECONDS)  # ty: ignore[missing-attribute]
    except Exception:
        logger.warning("The %s hook list failed", provider.provider_id, exc_info=True)
        return None
    return [asdict(hook) for hook in hooks]
