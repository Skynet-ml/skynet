"""Ask the CLI of a chat's last turn for the user's next message, with the model and the account of that turn.

One small turn runs apart from the chat: a new CLI process in an empty folder, with no tools and no MCP server of
Skynet, in the sandbox of :mod:`cli_turn_runner`. A CLI that has no switch against tools runs in its strictest
mode; each permission request gets a no, and its first tool call ends the turn with no suggestion. It keeps no session,
so the chat's own session, kept CLI, account choice and usage state stay as they are. It never moves to another CLI,
account or model. The user turns the feature off in the Chat settings; the window then sends no request, and no turn
runs.
"""

from __future__ import annotations

import tempfile
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from ..models.blackbox import CliSetup
from . import cli_accounts, cli_sandbox, cli_turn_runner

_TIMEOUT_SECONDS = 30.0
# The CLIs that turn every tool off for one turn. The others run with the ``strict`` rules of the runner.
_TOOL_FREE = frozenset({"codex-cli", "pi", "opencode"})
# The lowest effort of the CLIs that do not take ``low``. A CLI that does not offer an effort keeps its own.
_EFFORTS: dict[str, str | None] = {"pi": "off", "opencode": None}
# The parts of the user's setup that a suggestion does not need. OpenCode has no switch for them.
_SETUPS = {
    "codex-cli": CliSetup(skills=False, hooks=False, mcp_servers=False),
    "pi": CliSetup(instructions=False, skills=False, hooks=False, mcp_servers=False),
}

_lock = threading.Lock()
# What ends the running suggestion of each chat, by the chat's folder.
_running: dict[Path, threading.Event] = {}
# The CLI, the model and the account id of each chat's last turn. The picker can already show others.
_turns: dict[Path, tuple[str, str, str]] = {}
# What the user's window last sent. A turn that no message starts has no window to ask.
_wanted = False


def wanted(sent: bool | None) -> bool:
    """Tell whether a turn may ask its CLI for a suggestion, and keep what a window sent.

    A scheduled turn must start its CLI as the user's last message did, or it could not use the chat's kept CLI.

    Args:
        sent: The setting that came with the message, or ``None`` for a turn that no message starts.

    Returns:
        The setting; off until a window sends it.
    """
    global _wanted
    if sent is not None:
        _wanted = sent
    return _wanted


def turn_runs(chat_folder: Path, cli: str, model: str, account_id: str) -> None:
    """Keep what a chat's turn runs on, for the suggestion after it. A turn that switches account calls this again.

    Args:
        chat_folder: The chat's folder.
        cli: The chat provider id.
        model: The model, as the CLI names it.
        account_id: The account.
    """
    with _lock:
        _turns[chat_folder] = (cli, model, account_id)


def stop(chat_folder: Path) -> None:
    """End the suggestion that runs for a chat, because its next turn starts.

    Args:
        chat_folder: The chat's folder.
    """
    with _lock:
        if running := _running.get(chat_folder):
            running.set()


@contextmanager
def _only_one(chat_folder: Path) -> Generator[threading.Event]:
    """Hold the chat's one place for a suggestion; an older one ends.

    Args:
        chat_folder: The chat's folder.

    Yields:
        The event that ends this suggestion.
    """
    cancel = threading.Event()
    with _lock:
        if older := _running.get(chat_folder):
            older.set()
        _running[chat_folder] = cancel
    try:
        yield cancel
    finally:
        with _lock:
            if _running.get(chat_folder) is cancel:
                del _running[chat_folder]


def ask(messages: list[dict[str, str]], chat_folder: Path | None) -> str:
    """Run one turn that may not use a tool on what the chat's last turn ran on, and return its text.

    Args:
        messages: The system message and the user message of the suggestion prompt.
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.

    Returns:
        The text; empty when no turn of the chat ran since the app started, the CLI cannot run apart from the chat, its account is at a limit, it called a tool, or
        the turn fails.
    """
    with _lock:
        turn = _turns.get(chat_folder) if chat_folder else None
    if chat_folder is None or turn is None:
        return ""
    cli, model, account_id = turn
    # Claude Code writes a suggestion itself at the end of a turn (``SessionConfig.prompt_suggestions``). An agent
    # whose folder the sandbox does not know cannot read its sign-in there, so its process could only fail.
    if cli == "claude-code" or cli_sandbox.state_folder(cli, {}) is None:
        return ""
    try:
        account = cli_accounts.choose(cli, account_id, chat_folder)
    except cli_accounts.AccountError:
        return ""
    if account.limited or any(until > time.time() for until in account.window_limits.values()):
        return ""
    system, user = (message["content"] for message in messages)
    with _only_one(chat_folder) as cancel, tempfile.TemporaryDirectory(prefix="skynet-suggestion-") as folder:
        reply = cli_turn_runner.run_turn(
            cli,
            model,
            user,
            system=system,
            effort=_EFFORTS.get(cli, "low"),
            workdir=folder,
            tools=False,
            setup=_SETUPS.get(cli),
            timeout=_TIMEOUT_SECONDS,
            cancel=cancel,
            account=account.id,
            strict=cli not in _TOOL_FREE,
        )
    return "" if reply.error or reply.cancelled or cancel.is_set() else reply.text
