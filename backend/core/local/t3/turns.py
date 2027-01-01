"""Send a message to an engine chat, for the user and for the parts of Skynet that start turns themselves.

The engine keeps the chat and runs the turn. This module applies Skynet's rules around it, and gives the parts that
wait for a turn (schedules, pull requests, outside agents) the same event stream that Skynet's other turns have.
"""

import asyncio
import contextlib
import json
import logging
import re
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

from sqlalchemy.orm import Session

from ...config import settings
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.chat_stop import TurnEnd
from ...storage.models import AgentConversationModel
from .. import cli_accounts, wsl_engine
from ..chat_providers import registry
from ..chat_providers.base import LEGACY_TRUST_MODES, USER_AWAY, ChatMode
from ..cli_accounts import AccountError
from ..cli_model_rows import LONG_CONTEXT_SUFFIX
from ..cli_settings import switches_accounts
from . import own_modes
from .accounts import CURSOR, EngineAccount, engine_account, sync
from .client import T3Client, T3EngineError, T3InvalidError, T3RefusedError
from .engine import get_engine
from .history import create_chat, first_message, link_chats, old_chat
from .tools import CHAT_MODES, WORKING, _Backend, get_chat_tools, tool_server_for
from .turn_context import keep_notices, plain_text, turn_state, with_context
from .usage_data import get_usage_data
from .worktree_folder import open_worktree

logger = logging.getLogger(__name__)

PERMISSION_MODES = {mode.value: name for name, mode in CHAT_MODES.items()}
# Their CLIs take no MCP server of a chat, so a token for them would never be used.
_NO_TOOL_SERVER = frozenset({"muse", "pi"})
_MAX_TITLE = 80
# The engine stores the message before it answers, and its own list follows a moment later.
_FIND_SECONDS = 10.0
_START_SECONDS = 60
_ENDINGS = frozenset({"done", "error"})
_EFFORT_IDS = frozenset({"effort", "reasoningEffort"})
_CONTEXT = "contextWindow"
_ULTRACODE = "ultracode"
# A path such as "/data/rows.csv" also starts with a slash, and it is not a command.
_COMMAND = re.compile(r"/[^\s/]+(?:\s|$)")
OnEvent = Callable[[dict[str, Any]], None]


class ChatBusyError(Exception):
    """The chat cannot take a turn that Skynet starts now, but it can later."""


@dataclass(frozen=True)
class EngineTurn:
    """One message, and what a new chat needs. ``model`` is the engine's ``ModelChoice``."""

    chat_id: str
    message_id: str
    text: str
    # ``None`` keeps what the chat has.
    model: Mapping[str, Any] | None = None
    permission_mode: str | None = None
    interaction_mode: str | None = None
    folder: str = ""
    workspace: Mapping[str, Any] | None = None
    title: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    delivery: str | None = None
    # Nobody can answer a card, so the turn gets a refusal in its place.
    unattended: bool = False
    # The loosest mode that the user approved for the outside agent that sends this. ``None`` for the user's own.
    ceiling: str | None = None
    # The user's MCP servers that are on or off in a new chat, by name. An existing chat has its own.
    mcp_servers: Mapping[str, bool] | None = None
    # The setup form, the language and the time zone of the screen that sent the message.
    wizard_state: Mapping[str, Any] = field(default_factory=dict)
    locale: str | None = None
    timezone: str | None = None
    # ``repo_provider``, ``repository`` and ``repo_branch`` of a new chat that works on a remote repository.
    repository: Mapping[str, str | None] | None = None

    @property
    def limited(self) -> bool:
        """Tell whether the turn must never get a looser mode than it starts with.

        Returns:
            True for a turn that nobody watches, and for one of an outside agent.
        """
        return self.unattended or self.ceiling is not None


def _resolve(pick: str | None) -> tuple[str, str] | None:
    """Split a composer pick into its provider and its model.

    Args:
        pick: The pick, ``<provider_id>/<model>``.

    Returns:
        The provider's id and the model, or ``None`` when neither Skynet nor the engine has the provider.
    """
    prefix, _, model = str(pick or "").strip().partition("/")
    if prefix == CURSOR and model:
        return prefix, model
    resolved = registry.resolve(pick)
    return None if resolved is None else (resolved[0].provider_id, resolved[1])


def uses_engine(pick: str | None) -> bool:
    """Tell whether a model of the composer runs in the engine.

    Args:
        pick: The pick, ``<provider_id>/<model>``.

    Returns:
        True for a local CLI that the engine has.
    """
    resolved = _resolve(pick)
    if resolved is None:
        return False
    try:
        engine_account(resolved[0])
    except ValueError:
        return False
    return True


def _is_effort(option: Mapping[str, Any]) -> bool:
    """Tell whether an option of an engine model is its reasoning effort.

    Args:
        option: The option, as the engine lists it.

    Returns:
        True for the effort.
    """
    return option.get("role") == "reasoning" or option["id"] in _EFFORT_IDS


def keeps_model(current: str | None, pick: str) -> bool:
    """Tell whether a pick names the model that a chat already has, so the chat's own options stay.

    Args:
        current: The chat's model, as :func:`composer_choice` returns it.
        pick: The pick. An older one can have the 1M context in its id.

    Returns:
        True for the same model.
    """
    return current is not None and pick in (current, current + LONG_CONTEXT_SUFFIX)


def kept_account(own: Mapping[str, Any], current: str | None, pick: str) -> str | None:
    """Return the account that a chat keeps for a pick. Each turn stays on the account of the turn before it.

    Args:
        own: The chat's ``ModelChoice``, empty for a chat that the engine does not have.
        current: The chat's model, as :func:`composer_choice` returns it.
        pick: The pick, ``<provider_id>/<model>``.

    Returns:
        The engine's id of the account, or ``None`` when the pick names another CLI.

    Raises:
        T3RefusedError: The account of the chat does not exist any more. The user must choose who pays.
    """
    provider_id = pick.split("/", 1)[0]
    engine_id = own.get("account")
    if engine_id is None:
        return None
    if current is not None:
        return engine_id if current.split("/", 1)[0] == provider_id else None
    with contextlib.suppress(ValueError):
        # A removed account is on no list, so only its id tells which CLI it had.
        if engine_id in (engine_account(provider_id), engine_account(provider_id, engine_id.rpartition("-")[2])):
            raise T3RefusedError("refused", f"This account cannot be used: {AccountError('removed')}")
    return None


def _fast_pick(option: Mapping[str, Any]) -> Any:
    """Return the value that turns fast mode on in an option of an engine model, by the engine's own rule.

    Args:
        option: The option, as the engine lists it.

    Returns:
        The value, or ``None`` for an option that is not the speed.
    """
    if option["id"] == "fastMode" and option.get("type") == "boolean":
        return True
    if option["id"] != "serviceTier":
        return None
    choices = option.get("choices") or []
    named = next((entry["id"] for entry in choices if entry["id"] in ("fast", "priority")), None)
    return named or next((entry["id"] for entry in choices if entry.get("label") == "Fast"), None)


async def engine_model(
    client: T3Client,
    pick: str,
    effort: str | None = None,
    *,
    chat_id: str | None = None,
    engine_id: str | None = None,
    account_id: str | None = None,
    options: Mapping[str, Any] | None = None,
    fast: bool = False,
) -> dict[str, Any]:
    """Return the engine's ``ModelChoice`` of a composer pick, by the same rule as the browser's ``engineModelChoice``.

    The engine has the 1M context as an option and not in the model's id, and Ultracode as a switch and not as an
    effort, so an older pick of these becomes the option.

    Args:
        client: The engine's client.
        pick: The pick, ``<provider_id>/<model>``.
        effort: The reasoning effort, or ``None`` for the model's own.
        chat_id: The chat whose account pays; a new chat uses the default account.
        engine_id: The account that an engine chat keeps, as :func:`kept_account` returns it. It wins.
        account_id: Skynet's id of the account that the user picked, or ``None`` for the chat's account.
        options: The picks of the model's other options. What the model does not have stays out.
        fast: Whether fast mode is on. A speed in ``options`` wins.

    Returns:
        The choice.

    Raises:
        T3EngineError: No CLI has the model, or its account cannot be used.
    """
    resolved = _resolve(pick)
    if resolved is None:
        raise T3InvalidError("invalid", f"No CLI on this Mac has the model {pick}.")
    provider_id, model = resolved
    folder = local_workspace(chat_id) if chat_id else None
    if engine_id is None:
        try:
            account = await asyncio.to_thread(cli_accounts.choose, provider_id, account_id, folder)
            engine_id = engine_account(provider_id, account.id)
        except (AccountError, ValueError) as error:
            raise T3RefusedError("refused", f"This account cannot be used: {error}") from error
    choice: dict[str, Any] = {"account": engine_id, "model": model}
    picks = dict(options or {})
    plain = effort is None and not picks and not fast
    if plain and model != "default" and not model.endswith(LONG_CONTEXT_SUFFIX):
        return choice
    clis = await client.call("models", "listClis")
    rows = next((cli["models"] for cli in clis if cli["account"] == engine_id), [])
    row = next((row for row in rows if row["id"] == model), None)
    if row is None and model == "default":
        row = next((row for row in rows if row.get("isDefault")), None)
    if row is None and model.endswith(LONG_CONTEXT_SUFFIX):
        row = next((row for row in rows if row["id"] == model.removesuffix(LONG_CONTEXT_SUFFIX)), None)
        # The user's own choice of the context is newer than the suffix.
        picks.setdefault(_CONTEXT, "1m")
    if row is None:
        return choice
    choice["model"] = row["id"]
    offered = row.get("options") or []
    if effort == _ULTRACODE and any(each["id"] == _ULTRACODE and each.get("type") == "boolean" for each in offered):
        effort, picks[_ULTRACODE] = "xhigh", True
    # Skynet's own name of Codex's speed.
    if "service_tier" in picks:
        picks.setdefault("serviceTier", picks["service_tier"])
    chosen: dict[str, Any] = {}
    for option in offered:
        value = effort if _is_effort(option) else picks.get(option["id"])
        if value is None and fast:
            value = _fast_pick(option)
        if option.get("type") == "boolean":
            known = isinstance(value, bool)
        else:
            known = value in [entry["id"] for entry in option.get("choices") or []]
        if known:
            chosen[option["id"]] = value
    if chosen:
        choice["options"] = chosen
    return choice


async def composer_choice(client: T3Client, choice: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return the composer's pick and effort of an engine ``ModelChoice``, the reverse of :func:`engine_model`.

    Args:
        client: The engine's client.
        choice: The choice of a chat.

    Returns:
        ``<provider_id>/<model>`` and the reasoning effort. Each is ``None`` when it is not known.

    Raises:
        T3EngineError: The accounts cannot be read.
    """
    try:
        accounts = await sync(client)
    except AccountError as error:
        raise T3RefusedError("refused", f"The CLI accounts cannot be read: {error}") from error
    account = next((row for row in accounts if row.engine_id == choice.get("account")), None)
    if account is None:
        return None, None
    options, effort = choice.get("options") or {}, None
    if options:
        clis = await client.call("models", "listClis")
        rows = next((cli["models"] for cli in clis if cli["account"] == account.engine_id), [])
        row = next((row for row in rows if row["id"] == choice.get("model")), {})
        reasoning = {option["id"] for option in row.get("options") or [] if _is_effort(option)}
        effort = next((str(value) for key, value in options.items() if key in reasoning), None)
    return f"{account.provider_id}/{choice.get('model')}", effort


def _allowed_mode(mode: str, account: EngineAccount) -> str:
    """Return the permission mode that the chat really gets.

    Args:
        mode: The mode that the user picked.
        account: The account of the turn.

    Returns:
        Approval for each action in place of Auto when the settings of the account's organization turn Auto off.
        Else the picked mode.
    """
    if mode != PERMISSION_MODES[ChatMode.AUTO.value] or account.provider_id != "claude-code":
        return mode
    try:
        folder = cli_accounts.listing_env(account.provider_id, account.account_id)
    except AccountError:
        folder = {}
    provider = registry.PROVIDERS[account.provider_id]
    allowed = "auto_review" in registry.account_capabilities(provider, folder)
    return mode if allowed else PERMISSION_MODES[ChatMode.SUPERVISED.value]


def _title(text: str) -> str:
    """Make the first title of a chat from its first message.

    Args:
        text: The message.

    Returns:
        One short line.
    """
    line = " ".join(text.split())
    return (line if len(line) <= _MAX_TITLE else f"{line[: _MAX_TITLE - 1]}…") or "New chat"


async def _create(
    client: T3Client, username: str, turn: EngineTurn, account: EngineAccount, permission_mode: str
) -> str:
    """Make the engine's chat with its own tool server.

    Args:
        client: The engine's client.
        username: The chat's owner.
        turn: The chat's first message in the engine.
        account: The account of the turn.
        permission_mode: The chat's permission mode.

    Returns:
        The text to send, with the earlier messages of an old chat when its CLI session is gone.
    """

    def read() -> Any:
        """Read what Skynet stored for the chat.

        Returns:
            The stored chat, or ``None``.
        """
        with Session(_Backend.engine) as session:
            return old_chat(session, username, turn.chat_id, account.provider_id, account.account_id)

    old = await asyncio.to_thread(read) if _Backend.engine is not None else None
    folder = (old.folder if old else None) or turn.folder
    if folder and wsl_engine.is_on() and not folder.startswith("/"):
        raise T3RefusedError("refused", "The folder of this chat is on Windows, but the chat engine runs in WSL.")
    if not folder:
        # Each chat of the engine has a folder. A chat without a project gets its own empty one.
        if wsl_engine.is_on():
            try:
                folder = await asyncio.to_thread(wsl_engine.make_scratch, turn.chat_id)
            except OSError as error:
                raise T3RefusedError("refused", str(error)) from error
        else:
            path = local_workspace(turn.chat_id)
            await asyncio.to_thread(path.mkdir, parents=True, exist_ok=True)
            folder = str(path)
    chat: dict[str, Any] = {
        "id": turn.chat_id,
        "folder": folder,
        "title": (old.title if old else "") or turn.title or _title(turn.text),
        "model": dict(turn.model or {}),
        "permissionMode": permission_mode,
    }
    if turn.interaction_mode is not None:
        chat["interactionMode"] = turn.interaction_mode
    workspace = (old.workspace if old else None) or turn.workspace
    if workspace is not None:
        chat["workspace"] = dict(workspace)
    if account.provider_id not in _NO_TOOL_SERVER:
        server = await tool_server_for(turn.chat_id, username)
        if server is not None:
            chat["toolServer"] = server
            await get_chat_tools().renew(turn.chat_id, away=turn.message_id if turn.unattended else None)
    continues = await create_chat(client, turn.chat_id, chat, old)
    if turn.mcp_servers:
        await client.call("mcpScope", "setChat", turn.chat_id, dict(turn.mcp_servers))
    return turn.text if continues or old is None else first_message(old, turn.text)


async def _update(
    client: T3Client,
    username: str,
    chat: Mapping[str, Any],
    turn: EngineTurn,
    account: EngineAccount,
    permission_mode: str,
) -> None:
    """Give an existing chat the choices of the new message, and make its tools ready.

    Args:
        client: The engine's client.
        username: The chat's owner.
        chat: The engine's summary of the chat.
        turn: The message.
        account: The account of the turn.
        permission_mode: The permission mode of the message.
    """
    chat_id = turn.chat_id
    if turn.model is not None and _choice(turn.model) != _choice(chat["model"]):
        await client.call("turns", "setModel", chat_id, dict(turn.model))
    if permission_mode != chat["permissionMode"]:
        # With the mode that Skynet read, the engine tells which one a phone set after the read.
        if turn.limited:
            await own_modes.limit(client, chat_id, permission_mode, chat["permissionMode"], turn.message_id)
        else:
            await own_modes.set_newest(client, chat_id, permission_mode, chat["permissionMode"])
    if turn.interaction_mode is not None and turn.interaction_mode != chat.get("interactionMode"):
        await client.call("turns", "setInteractionMode", chat_id, turn.interaction_mode)
    if settings.local_state_dir:
        await get_chat_tools().before_turn(
            client,
            chat,
            away=turn.message_id if turn.unattended else None,
            username=None if account.provider_id in _NO_TOOL_SERVER else username,
        )


def _choice(model: Mapping[str, Any]) -> tuple[Any, Any, dict[str, Any]]:
    """Return a model choice in a form that compares.

    Args:
        model: The engine's ``ModelChoice``.

    Returns:
        The account, the model and the options.
    """
    return model.get("account"), model.get("model"), dict(model.get("options") or {})


async def open_turn(username: str, turn: EngineTurn, *, on_event: OnEvent | None = None) -> "EngineRun":
    """Send one message and follow its turn.

    Args:
        username: The chat's owner.
        turn: The message.
        on_event: Gets each event of the turn, as in Skynet's other turns.

    Returns:
        The turn. It works also when nobody reads it.

    Raises:
        ChatBusyError: Another turn works, so a turn that nobody watches must wait.
        T3EngineError: The engine does not take the message.
    """
    client = get_engine().client()
    restore = partial(own_modes.give_back, client, turn.chat_id, turn.message_id) if turn.limited else None
    run = EngineRun(username, turn, on_event, restore)
    try:
        async with own_modes.lock(turn.chat_id):
            await run.start(client, await _prepare(client, username, turn, run))
    except BaseException:
        # A cancelled start must not keep the mode or the screen of the turn. After the send, the follower does it.
        if not run.follows:
            run.leave_screen()
            run.mode.over = True
            if restore is not None:
                await restore()
        raise
    finally:
        if not turn.limited:
            run.mode.over = True
    await _open_worktree(turn.chat_id)
    return run


async def _prepare(client: T3Client, username: str, turn: EngineTurn, run: "EngineRun") -> dict[str, Any]:
    """Make the chat ready for one message. The caller holds the lock of the chat.

    Args:
        client: The engine's client.
        username: The chat's owner.
        turn: The message.
        run: Gets what to do when the engine takes the message, or does not.

    Returns:
        The engine's ``SendInput``.

    Raises:
        ChatBusyError: Another turn works, so a turn that nobody watches must wait.
        T3EngineError: The engine does not take the message.
    """
    try:
        accounts = await sync(client)
    except AccountError as error:
        raise T3RefusedError("refused", f"The CLI accounts cannot be read: {error}") from error
    chat = next((row for row in await client.call("threads", "list") if row["id"] == turn.chat_id), None)
    if turn.unattended and chat is not None and chat["status"] in WORKING:
        raise ChatBusyError("The chat works on another turn.")
    # The mode of the chat when the message came. Only a debt that is paid next can change it without the user.
    seen = chat["permissionMode"] if chat is not None and not own_modes.owes(turn.chat_id) else None
    try:
        picked = await own_modes.settle(client, turn.chat_id, turn.permission_mode, joins=turn.delivery == "steer")
    except own_modes.HeldModeError as error:
        if turn.unattended:
            raise ChatBusyError("The chat waits for its own permission mode.") from error
        raise
    if turn.limited:
        # The schedule or the agent chose its mode, and no composer shows an old one.
        picked = turn.permission_mode
    chat = next((row for row in await client.call("threads", "list") if row["id"] == turn.chat_id), None)
    model = turn.model or (chat["model"] if chat else {})
    account = next((row for row in accounts if row.engine_id == model.get("account")), None)
    if account is None:
        raise T3InvalidError("invalid", "This chat has no account of a CLI.")
    asked = picked or PERMISSION_MODES[ChatMode.SUPERVISED.value]
    if turn.ceiling is not None:
        asked = own_modes.stricter(asked, turn.ceiling)
    if turn.locale is not None:
        # Skynet's own message comes from no screen, so the chat keeps the one it has.
        run.undo_screen = get_chat_tools().set_screen(
            turn.chat_id,
            turn.message_id,
            turn.wizard_state,
            turn.locale,
            working=chat is not None and chat.get("status") in WORKING,
        )
    text = turn.text
    if chat is None:
        run.mode.given = await asyncio.to_thread(_allowed_mode, asked, account)
        text = await _create(client, username, turn, account, run.mode.given)
    message: dict[str, Any] = {
        "messageId": turn.message_id,
        "text": text,
        "attachments": turn.attachments,
        "switchAccountAtLimit": await asyncio.to_thread(switches_accounts, account.provider_id),
    }
    if turn.delivery is not None:
        message["delivery"] = turn.delivery
    if chat is not None:
        async with own_modes.changing(turn.chat_id):
            await _take_mode(client, username, chat, turn, account, run.mode, picked, seen or chat["permissionMode"])
    # The runners store the chat's id at the first event, and that needs Skynet's own row.
    chats = await client.call("threads", "list")
    await asyncio.to_thread(_link, username, chats, turn.chat_id, turn.repository if chat is None else None)
    message["text"] = await _with_context(client, username, turn, text, chats, account, run.told, new=chat is None)
    return message


async def _take_mode(
    client: T3Client,
    username: str,
    chat: Mapping[str, Any],
    turn: EngineTurn,
    account: EngineAccount,
    mode: own_modes.TurnMode,
    picked: str | None,
    seen: str,
) -> None:
    """Choose the mode of a message for an existing chat, and update the chat.

    The caller holds the chat's mode, so no pick of the user gets lost between the read and the change.

    Args:
        client: The engine's client.
        username: The chat's owner.
        chat: The engine's summary of the chat.
        turn: The message.
        account: The account of the turn.
        mode: Gets the mode of the turn.
        picked: The mode of the message, or ``None`` for the chat's own.
        seen: The mode of the chat when the message came.

    Raises:
        ChatBusyError: A turn or messages of the user must not get the mode of this one.
        T3EngineError: The engine does not take a change.
    """
    _check_mode(turn)
    row = next((row for row in await client.call("threads", "list") if row["id"] == turn.chat_id), chat)
    now = row["permissionMode"]
    if turn.limited:
        # The user can join this turn from a phone, so it never allows more than the chat.
        asked = own_modes.stricter(own_modes.stricter(picked or now, now), turn.ceiling or now)
    else:
        # The user can pick a mode while the message starts, here or on a phone. The newer pick wins.
        asked = now if mode.repicked or now != seen else picked or now
    mode.given = await asyncio.to_thread(_allowed_mode, asked, account)
    if turn.limited:
        await _hold(client, turn, mode, row, own_modes.own(turn.chat_id, now))
    await _update(client, username, {**chat, "permissionMode": now}, turn, account, mode.given)
    if mode.given != now:
        row = next((row for row in await client.call("threads", "list") if row["id"] == turn.chat_id), row)
        shown = row["permissionMode"]
        if turn.limited:
            mode.given = own_modes.stricter(mode.given, shown)
        else:
            # A pick on a phone can have won, and the organization can forbid it.
            while (allowed := await asyncio.to_thread(_allowed_mode, shown, account)) != shown:
                shown = await own_modes.set_newest(client, turn.chat_id, allowed, shown)
            mode.given = shown
    if not turn.limited and mode.given != now:
        # The engine's own way to the side chats would also widen one that works on an unwatched turn.
        await own_modes.pick_for_side_chats(client, turn.chat_id, mode.given)


def _check_mode(turn: EngineTurn) -> None:
    """Refuse the message when the answer of a pick got lost while it started. The caller holds the chat's mode.

    Args:
        turn: The message.

    Raises:
        ChatBusyError: A turn that nobody watches must wait.
        T3RefusedError: The mode of the chat is not known.
    """
    try:
        own_modes.check(turn.chat_id)
    except own_modes.HeldModeError as error:
        if turn.unattended:
            raise ChatBusyError("The chat waits for its own permission mode.") from error
        raise


async def _hold(
    client: T3Client, turn: EngineTurn, mode: own_modes.TurnMode, chat: Mapping[str, Any], own: str
) -> None:
    """Store the chat's own mode before a turn with a limit gets a stricter one. The caller holds the chat's mode.

    Args:
        client: The engine's client.
        turn: The message.
        mode: Has the mode of the turn.
        chat: The engine's summary of the chat.
        own: The chat's own mode.

    Raises:
        ChatBusyError: A turn or messages of the user must not get the mode of this one.
        T3EngineError: The mode cannot be stored.
    """
    now, given = chat["permissionMode"], str(mode.given)
    if given != now:
        # A message makes T3 start a held queue again, and the user's messages would get the mode of this turn.
        queued = (await client.call("threads", "get", turn.chat_id)).get("queued")
        if queued or chat["status"] in WORKING:
            raise ChatBusyError("Another message of this chat has another permission mode.")
    # The engine can continue the turn of an agent after a restart of the app, so its limit is always stored.
    if given != now or turn.ceiling is not None:
        own_modes.remember(turn.chat_id, own, given, turn.message_id)


async def _with_context(
    client: T3Client,
    username: str,
    turn: EngineTurn,
    text: str,
    chats: list[dict[str, Any]],
    account: EngineAccount,
    told: list[Callable[[], None]],
    *,
    new: bool,
) -> str:
    """Add what the agent must know to a message.

    Args:
        client: The engine's client.
        username: The chat's owner.
        turn: The message.
        text: The text to send.
        chats: The engine's chats.
        account: The account of the turn.
        told: Gets what takes the notices in the message.
        new: Whether this is the chat's first message.

    Returns:
        The text to send. A command of the CLI gets no notes.
    """
    text = plain_text(text)
    if _Backend.engine is None or _COMMAND.match(turn.text):
        return text
    chat = next((row for row in chats if row["id"] == turn.chat_id), {})
    folder = str(chat.get("worktreePath") or chat.get("folder") or turn.folder)
    snapshot = None if new else await client.call("threads", "get", turn.chat_id)
    state = await asyncio.to_thread(turn_state, _Backend.engine, turn.chat_id, folder, turn.wizard_state)
    return await asyncio.to_thread(
        with_context,
        _Backend.engine,
        username,
        turn.chat_id,
        text,
        state,
        snapshot,
        locale=turn.locale,
        timezone=turn.timezone,
        has_tools=bool(settings.local_state_dir) and account.provider_id not in _NO_TOOL_SERVER,
        told=told,
    )


async def _open_worktree(chat_id: str) -> None:
    """Let Skynet's file tree, search and list of changes open the chat's worktree.

    Args:
        chat_id: The chat, whose turn works already.
    """
    try:
        await open_worktree(chat_id)
    except Exception as error:
        # The turn goes on without it. The text of the error can hold a path, so only its kind goes to the log.
        logger.warning("Could not open the worktree of a chat: %s", type(error).__name__)


def _link(
    username: str, chats: list[dict[str, Any]], chat_id: str, repository: Mapping[str, str | None] | None
) -> None:
    """Add Skynet's own row of the chat.

    Args:
        username: The chat's owner.
        chats: The engine's chats.
        chat_id: The chat.
        repository: The remote repository of a new chat. The engine knows only folders.
    """
    if _Backend.engine is None:
        return
    with Session(_Backend.engine) as session:
        if link_chats(session, username, [chat for chat in chats if chat["id"] == chat_id]):
            session.flush()
            row = session.get(AgentConversationModel, chat_id)
            if repository is not None and row is not None:
                for name, value in {**repository, "repo_path": None}.items():
                    setattr(row, name, value)
            session.commit()


async def start_turn(username: str, turn: EngineTurn) -> str:
    """Send one message of the user.

    Args:
        username: The chat's owner.
        turn: The message.

    Returns:
        The chat.

    Raises:
        T3EngineError: The engine does not take the message.
    """
    return (await open_turn(username, turn)).conversation_id


async def chat_summary(chat_id: str) -> dict[str, Any] | None:
    """Read a chat in the engine.

    Args:
        chat_id: The chat.

    Returns:
        The summary, or ``None`` when the engine does not run or has no such chat.
    """
    try:
        chats = await get_engine().client().call("threads", "list")
    except T3EngineError:
        return None
    return next((chat for chat in chats if chat["id"] == chat_id), None)


async def engine_started() -> None:
    """Wait while the engine starts, so that the start of the app does not look like an engine without chats.

    Raises:
        ChatBusyError: The engine needs too long.
    """
    for _ in range(_START_SECONDS * 5):
        if get_engine().status()["state"] != "starting":
            return
        await asyncio.sleep(0.2)
    raise ChatBusyError("The engine starts.")


async def any_working() -> bool:
    """Tell whether a chat of the engine works now. A chat that waits for the user does not.

    Returns:
        The answer; False when the engine does not run.
    """
    try:
        chats = await get_engine().client().call("threads", "list")
    except T3EngineError:
        return False
    return any(chat["status"] in WORKING - {"waiting"} for chat in chats)


class EngineRun:
    """One turn of the engine. It has the form of the response that Skynet's other turns give to the runners."""

    # Holds the tasks, because the loop itself keeps only a weak reference.
    _tasks: set[asyncio.Task[None]] = set()

    def __init__(
        self,
        username: str,
        turn: EngineTurn,
        on_event: OnEvent | None,
        restore: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        """Store the turn.

        Args:
            username: The chat's owner.
            turn: The message.
            on_event: Gets each event.
            restore: Gives the chat its own permission mode back when the turn ends.
        """
        self.conversation_id = turn.chat_id
        self.turn_end = TurnEnd(owner=username)
        self.turn_id: str | None = None
        self.finished = False
        # The cards of the CLI itself. The engine takes their answers, and Skynet's gate takes the others.
        self.cards: set[str] = set()
        # What takes the notices in the message. It runs only after the engine took the message.
        self.told: list[Callable[[], None]] = []
        # What takes the wizard fields of the message back.
        self.undo_screen: Callable[[], None] | None = None
        self.mode = own_modes.TurnMode(turn.chat_id, turn.message_id, turn.limited)
        self._turn = turn
        self._on_event = on_event
        self._restore = restore
        self._events: list[dict[str, Any]] = []
        self._news = asyncio.Condition()
        self._placed = asyncio.Event()
        self._ended: set[str] = set()
        # The engine shows a new turn only a moment after it took the message.
        self._seen = False
        self._active = False
        self._earlier: set[str | None] = {None}
        self._client: T3Client | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def follows(self) -> bool:
        """Tell whether the follower exists. It gives the chat its own permission mode back.

        Returns:
            The answer.
        """
        return self._task is not None

    def leave_screen(self) -> None:
        """Give the chat's tools the wizard fields of before, because the agent never got the message."""
        if self.undo_screen is not None:
            self.undo_screen()

    async def keep_limit(self, client: T3Client) -> None:
        """Take a looser mode back that the chat got while the message started. A phone can set one without Skynet.

        Args:
            client: The engine's client.

        Raises:
            ChatBusyError: A turn or messages of the user must not get the mode of this turn.
            T3EngineError: The engine does not take the mode.
        """
        _check_mode(self._turn)
        given = self.mode.given
        if not self.mode.limited or given is None:
            return
        chats = await client.call("threads", "list")
        chat = next((row for row in chats if row["id"] == self.conversation_id), None)
        if chat is None:
            raise T3RefusedError("refused", "The permission mode of this chat cannot be read.")
        now = chat["permissionMode"]
        if own_modes.stricter(given, now) == now:
            return
        # The chat showed the mode of the turn before, so this looser one is newer than the stored one.
        await _hold(client, self._turn, self.mode, chat, now)
        await own_modes.limit(client, self.conversation_id, given, now, self._turn.message_id)
        chats = await client.call("threads", "list")
        shown = next((row["permissionMode"] for row in chats if row["id"] == self.conversation_id), given)
        self.mode.given = own_modes.stricter(given, shown)

    async def start(self, client: T3Client, message: dict[str, Any]) -> None:
        """Follow the chat, then send the message, so no event is lost.

        Args:
            client: The engine's client.
            message: The engine's ``SendInput``.

        Raises:
            T3EngineError: The engine does not take the message.
        """
        self._client = client
        sent: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._follow(client, message, sent))
        self._tasks.add(self._task)
        self._task.add_done_callback(self._tasks.discard)
        try:
            # A caller that goes away must not end the turn's follower.
            await asyncio.shield(sent)
        except asyncio.CancelledError:
            # The caller holds the lock of the chat. Before the answer, the next message would repeat the notices.
            await asyncio.wait({sent})
            raise

    async def _follow(self, client: T3Client, message: dict[str, Any], sent: asyncio.Future[None]) -> None:
        """Send the message and read the chat until the turn ends.

        Args:
            client: The engine's client.
            message: The engine's ``SendInput``.
            sent: Gets the engine's answer to the message.
        """
        gate: asyncio.Task[None] | None = None
        taken = False
        try:
            before = await client.call("threads", "get", self.conversation_id)
            known = {row["turnId"] for row in before.get("queued") or []}
            self._earlier |= {before.get("activeTurnId"), *known}
            async with get_usage_data().watched(client.stream(self.conversation_id)) as updates:
                # A pick of the user that came before this send reaches the engine first.
                async with own_modes.changing(self.conversation_id):
                    await self.keep_limit(client)
                    await client.call("turns", "send", self.conversation_id, message)
                taken = True
                for take in self.told:
                    await asyncio.to_thread(take)
                sent.set_result(None)
                await self._publish({"event": "conversation_meta", "data": {"conversation_id": self.conversation_id}})
                self.turn_id = await self._find(client, str(message["text"]), known)
                self._placed.set()
                self.mode.placed = True
                gate = asyncio.create_task(self._gate())
                async for update in updates:
                    if await self._read(client, update):
                        break
        except T3EngineError as error:
            if not sent.done():
                sent.set_exception(error)
                return
            await self._publish({"event": "error", "data": {"code": error.code, "error": error.message}})
        except Exception as error:
            if sent.done():
                logger.exception("Could not follow a turn of the engine")
                await self._publish({"event": "error", "data": {"code": "failed", "error": "The turn was lost."}})
            else:
                sent.set_exception(error)
        finally:
            if not taken:
                self.leave_screen()
            if gate is not None:
                gate.cancel()
            if not sent.done():
                sent.cancel()
            self.mode.over = True
            try:
                if self._restore is not None:
                    await self._restore()
            finally:
                self.finished = True
                self._placed.set()
                async with self._news:
                    self._news.notify_all()

    async def _find(self, client: T3Client, text: str, known: set[str]) -> str:
        """Find the engine's id of the turn.

        Args:
            client: The engine's client.
            text: The text that went to the engine.
            known: The turns that waited in the queue before.

        Returns:
            The id.

        Raises:
            T3EngineError: The chat does not show the message.
        """
        for _ in range(int(_FIND_SECONDS / 0.1)):
            snapshot = await client.call("threads", "get", self.conversation_id)
            for message in snapshot["messages"]:
                if message["id"] == self._turn.message_id and message.get("turnId"):
                    return str(message["turnId"])
            # A message that waits is not among the messages, and the queue does not name it.
            for row in snapshot.get("queued") or []:
                if row["turnId"] not in known and row["text"] == text:
                    return str(row["turnId"])
            await asyncio.sleep(0.1)
        raise T3EngineError("not_found", "The chat does not show the message.")

    async def _read(self, client: T3Client, update: Mapping[str, Any]) -> bool:
        """Read one update of the chat.

        Args:
            client: The engine's client.
            update: The update.

        Returns:
            True when the turn is over.
        """
        kind = update.get("type")
        if kind == "frame" and update.get("turnId") == self.turn_id:
            frame = update["frame"]
            await self._frame(client, frame)
            return frame["event"] == "turn_end"
        if kind not in ("snapshot", "chat"):
            return False
        # A turn that was dropped before its start has no last frame, and a lost connection can hide it.
        snapshot = await client.call("threads", "get", self.conversation_id)
        active, status = snapshot.get("activeTurnId"), snapshot["chat"]["status"]
        if self.turn_id == active or any(row["turnId"] == self.turn_id for row in snapshot.get("queued") or []):
            self._seen = True
            self._active = self._active or self.turn_id == active
            return False
        frames = [
            frame
            for message in snapshot["messages"]
            if message.get("turnId") == self.turn_id
            for frame in message.get("frames") or []
        ]
        if not any(frame["event"] == "turn_end" for frame in frames):
            # Between the queue and the start a turn is in neither place for a moment. Its message is in the
            # chat then, and the engine can still name the turn before it, or no turn, as the active one.
            taken = any(message.get("turnId") == self.turn_id for message in snapshot["messages"])
            if taken and not self._active and active in self._earlier:
                return False
            return self._seen and (active is not None or status not in WORKING)
        for frame in frames:
            if frame["event"] in _ENDINGS - self._ended:
                await self._frame(client, frame)
        return True

    async def _frame(self, client: T3Client, frame: Mapping[str, Any]) -> None:
        """Answer the cards that nobody has to see, and publish the rest.

        Args:
            client: The engine's client.
            frame: One frame of the turn.
        """
        event, data = str(frame["event"]), frame.get("data") or {}
        if event == "pending_approval" and await get_chat_tools().decides(
            self.conversation_id, str(data.get("tool")), data.get("arguments") or {}
        ):
            # Skynet's own gate asks about this call, so the CLI's card would ask a second time.
            await self._answer(client, "answerApproval", {"requestId": data["id"], "decision": "accept"})
            return
        if self._turn.unattended and event == "pending_approval":
            await self._answer(client, "answerApproval", {"requestId": data["id"], "decision": "decline"})
            result = {"id": data["id"], "tool": data.get("tool"), "result": USER_AWAY}
            frame = {"event": "tool_end", "data": result}
        elif self._turn.unattended and event == "user_input_request":
            await self._answer(client, "dismissQuestion", data["request_id"])
            result = {"id": data["request_id"], "tool": "ask_user", "result": USER_AWAY}
            frame = {"event": "tool_end", "data": result}
        elif event in ("pending_approval", "user_input_request"):
            self.cards.add(str(data.get("id") or data.get("request_id")))
        self._ended.add(str(frame["event"]))
        await self._publish({"data": {}, **frame})

    async def _answer(self, client: T3Client, method: str, answer: Any) -> None:
        """Answer a card of the engine.

        Args:
            client: The engine's client.
            method: The method of the engine's ``approvals``.
            answer: Its argument.
        """
        try:
            await client.call("approvals", method, self.conversation_id, answer)
        except T3EngineError as error:
            if method == "dismissQuestion" and error.code == "unsupported":
                # This CLI cannot go on without an answer, and nobody is there to give one.
                await self.stop()
                return
            # The user or the CLI was faster.
            logger.info("A card of the engine was not answered: %s", error.code)

    async def _gate(self) -> None:
        """Publish the cards of Skynet's own tools while the turn works."""
        if not settings.local_state_dir:
            return
        async with get_chat_tools().events(self.conversation_id) as events:
            async for event in events:
                if event["event"] != "tool_end" or event["data"].get("result") == USER_AWAY:
                    await self._publish(event)

    async def _publish(self, event: dict[str, Any]) -> None:
        """Give one event to the readers.

        Args:
            event: The event.
        """
        if self._on_event is not None:
            self._on_event(event)
        async with self._news:
            self._events.append(event)
            self._news.notify_all()

    async def events(self) -> AsyncGenerator[dict[str, Any]]:
        """Read the turn from its start to its end.

        Yields:
            Each event.
        """
        read = 0
        while True:
            async with self._news:
                while not self.finished and len(self._events) == read:
                    await self._news.wait()
                news = self._events[read:]
            for event in news:
                yield event
            read += len(news)
            if self.finished and read == len(self._events):
                return

    @property
    def body_iterator(self) -> AsyncGenerator[str]:
        """The turn as the text of an event stream. The turn stops when its reader is cancelled.

        Returns:
            The text.
        """
        return self._body()

    async def _body(self) -> AsyncGenerator[str]:
        """Write each event as text.

        Yields:
            One event.
        """
        async with contextlib.aclosing(self.events()) as events:
            async for event in events:
                yield f"event: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"

    async def stop(self) -> None:
        """Stop the turn, or drop it when it still waits for its start. Other turns of the chat go on."""
        # The engine shows the turn a moment after it took the message.
        await self._placed.wait()
        if self.finished or self._client is None or self.turn_id is None:
            return
        with contextlib.suppress(T3EngineError):
            snapshot = await self._client.call("threads", "get", self.conversation_id)
            waiting = {row["turnId"]: row["text"] for row in snapshot.get("queued") or []}
            if self.turn_id in waiting:
                await self._client.call("turns", "cancelQueued", self.conversation_id, self.turn_id)
                keep_notices(self.conversation_id, waiting[self.turn_id])
            elif snapshot.get("activeTurnId") == self.turn_id:
                await self._client.call("turns", "stop", self.conversation_id)

    async def close(self) -> None:
        """Stop the turn when it still works, and wait a moment for its last events."""
        await self.stop()
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task}, timeout=_FIND_SECONDS)
            self._task.cancel()


async def open_backend_turn(
    username: str,
    text: str,
    *,
    chat_id: str | None,
    pick: str | None,
    effort: str | None = None,
    trust_mode: str | None = None,
    options: Mapping[str, Any] | None = None,
    account_id: str | None = None,
    fast: bool = False,
    interaction_mode: str | None = None,
    home_id: str | None = None,
    title: str = "",
    on_event: OnEvent | None = None,
) -> EngineRun | None:
    """Send a message that Skynet itself starts while nobody watches.

    Args:
        username: The chat's owner.
        text: The message.
        chat_id: The chat, or ``None`` for a new one.
        pick: The composer's model, or ``None`` for the chat's own.
        effort: The reasoning effort, or ``None``.
        trust_mode: The chat mode, or ``None`` for the chat's own.
        options: The picks of the model's other options.
        account_id: Skynet's id of the account of the turn that this one continues, for a chat that the engine does
            not have yet. ``None`` for the chat's account.
        fast: Whether that turn had fast mode.
        interaction_mode: ``plan``, ``default``, or ``None`` for the chat's own.
        home_id: The chat whose folder, account and options a new chat gets.
        title: The title of a new chat.
        on_event: Gets each event of the turn.

    Returns:
        The turn, or ``None`` when the chat does not belong to the engine.

    Raises:
        ChatBusyError: The chat works on another turn, or the engine still starts.
        T3EngineError: The engine does not take the message.
    """
    on_engine = await asyncio.to_thread(uses_engine, pick)
    await engine_started()
    chat = await chat_summary(chat_id) if chat_id is not None else None
    if chat is None and not on_engine:
        return None
    if chat is not None and chat["status"] in WORKING:
        raise ChatBusyError("The chat works on another turn.")
    client = get_engine().client()
    model = None
    if on_engine and pick:
        # The engine knows the chat's account and options; Skynet's own store has only the default account.
        home = await chat_summary(home_id) if chat_id is None and home_id is not None else chat
        own = home["model"] if home is not None else {}
        current = (await composer_choice(client, own))[0] if own else None
        kept = own.get("options", {}) if keeps_model(current, pick) else {}
        picks = kept | dict(options or {})
        model = await engine_model(
            client,
            pick,
            effort,
            chat_id=chat_id or home_id,
            engine_id=kept_account(own, current, pick),
            account_id=account_id,
            options=picks,
            fast=fast,
        )
        if kept:
            model["options"] = kept | model.get("options", {})
    mode = LEGACY_TRUST_MODES.get(trust_mode) or ChatMode(trust_mode) if trust_mode else None
    turn = EngineTurn(
        chat_id=chat_id or str(uuid.uuid4()),
        message_id=str(uuid.uuid4()),
        text=text,
        model=model,
        permission_mode=PERMISSION_MODES[mode.value] if mode else None,
        interaction_mode=interaction_mode,
        title=title,
        unattended=True,
    )
    if chat_id is None and home_id is not None:
        folder, workspace = await _place(username, home_id)
        turn = replace(turn, folder=folder, workspace=workspace)
    return await open_turn(username, turn, on_event=on_event)


async def _place(username: str, chat_id: str) -> tuple[str, dict[str, Any] | None]:
    """Return where a chat works, for a new chat that works in the same place.

    Args:
        username: The chat's owner.
        chat_id: The chat.

    Returns:
        The project folder, empty for none, and the engine's ``Workspace``.
    """
    chat = await chat_summary(chat_id)
    if chat is not None:
        if not chat.get("worktreePath"):
            return chat["folder"], None
        place = {"type": "existing-worktree", "path": chat["worktreePath"]}
        return chat["folder"], place | ({"branch": chat["branch"]} if chat.get("branch") else {})

    def read() -> tuple[str, dict[str, Any] | None]:
        """Read the place of a chat that the engine does not have yet.

        Returns:
            As in :func:`_place`.
        """
        with Session(_Backend.engine) as session:
            old = old_chat(session, username, chat_id, "")
        return (old.folder or "", old.workspace) if old else ("", None)

    return await asyncio.to_thread(read) if _Backend.engine is not None else ("", None)
