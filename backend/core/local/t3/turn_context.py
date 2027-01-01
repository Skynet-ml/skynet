"""What Skynet tells the agent of an engine chat beside the user's message.

The engine has no setting for the instructions of one chat, and not each CLI reads the instructions of an MCP
server. So the message carries them, in one block behind the user's text. The chat's screens cut the block off.
The full instructions go out one time, and again when they change or when a rewind removed them.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...api.errors import DomainError
from ...brand import APP_NAME
from ...config import settings
from ...connectors import github, repo_hosts
from ...connectors.credentials import connector_secret
from ...connectors.oauth import refresh_outage
from ...connectors.vault import ConnectorVault
from ...service_gateway.agents.attachment_sandbox import chat_file_loader, local_workspace
from ...service_gateway.agents.background_calls import command_notices_block
from ...service_gateway.agents.code import _reply_language
from ...service_gateway.agents.computer_tools import computer_available
from ...service_gateway.agents.deferred_tools import CALL_TOOL, SEARCH_TOOL
from ...service_gateway.agents.feedback import FeedbackTarget
from ...service_gateway.agents.folder_workspace import saved_setup_secrets
from ...service_gateway.agents.generalist import (
    _CUSTOM_INSTRUCTIONS_PROMPT,
    WizardState,
    _screen_complete,
    _TurnAuthoringFlag,
    ask_user_tool,
    cli_chat_instructions,
    job_notices_block,
    screen_nav_tools,
    screen_signature,
    screen_snapshot,
    screen_tools,
    tools_for,
)
from ...service_gateway.agents.workspace_tools import SOURCE_FIELDS, workspace_tools
from ...storage.models import AgentConversationModel, SetupDraftModel, UserModel
from ...worker.chat_schedules import valid_timezone

logger = logging.getLogger(__name__)

# The engine refuses a longer message.
_MAX_MESSAGE = 120_000
_OPEN = '\n\n<skynet_context id="'
_CLOSE = "\n</skynet_context>"
_ID = re.compile(r"([0-9a-f]{12})\">\n")
# A search hit begins a few words before the match, so this many letters name its place.
_HIT_START = 60
# A model reads a tag with other letters or spaces as the same tag.
_TAG = re.compile(r"<(?=\s*/?\s*skynet_context)", re.IGNORECASE)
# T3 writes this line above a message of a guest, and T3's own screens send one without Skynet's check.
_GUEST = re.compile(r"Message from guest [^\n]+, sent by the owner:\n\n")
# An old chat's messages in front of its first new one (``history.py``).
_EARLIER = re.compile(r"<earlier_conversation>\n.*?\n</earlier_conversation>\n\n", re.DOTALL)
_NOTICES = re.compile(r"<(job|command)_notices>\n[^<]*\n</\1_notices>")
# The notices of the messages that left the queue before the agent got them, for each chat. Only this memory has
# them: the job store counts them as told, so they are lost when the app quits before the user's next message.
_UNTOLD: dict[str, list[str]] = {}
_SCREEN_NOTE = f"""\
The MCP server ``skynet`` has the tools of this screen: {{names}}. When your own list lacks one of them, read its \
schema with that server's ``{SEARCH_TOOL}`` and run it with ``{CALL_TOOL}``. There is no ``submit`` tool: your \
reply is the assistant message. Call ``continue_to_next_screen`` for this screen only, then end the turn."""
_NO_TOOLS = (
    f"You run inside the {APP_NAME} app. This CLI cannot take the app's own tools, so you cannot set up, start or "
    "follow an optimization run. When the user asks for that, tell them to pick a model of another CLI."
)


def turn_state(engine: Any, chat_id: str, folder: str, browser: Mapping[str, Any]) -> WizardState:
    """Return the wizard fields that a chat's tools work with.

    Args:
        engine: The database engine.
        chat_id: The chat.
        folder: The folder that the chat's CLI works in.
        browser: The wizard fields that came with the message.

    Returns:
        The browser's fields for a chat with a wizard screen. Any other chat works in its own folder or
        repository, so the browser's source fields leave, except in a chat without one that has a setup draft.
    """
    if "wizard_screen" in browser:
        return WizardState(**browser)
    own: WizardState = {}
    if folder and folder != str(local_workspace(chat_id)):
        own = {"repo_provider": "local", "repo_path": folder}
    elif engine is not None:
        with Session(engine) as session:
            row = session.get(AgentConversationModel, chat_id)
            if row is not None and row.repository and row.repo_provider in repo_hosts.HOSTS:
                own = {"repo_provider": row.repo_provider, "repository": row.repository}
                if row.repo_branch:
                    own["repo_branch"] = row.repo_branch
            elif browser and session.scalar(
                select(SetupDraftModel.conversation_id).where(
                    SetupDraftModel.conversation_id == chat_id, SetupDraftModel.deleted.is_(False)
                )
            ):
                return WizardState(**browser)
    kept = {key: value for key, value in browser.items() if key not in SOURCE_FIELDS}
    return WizardState(**kept, **own)


def repository_token(engine: Any, username: str, state: Mapping[str, Any]) -> str | None:
    """Load the user's token for the repository host of a setup.

    Args:
        engine: The database engine.
        username: The chat's owner.
        state: The wizard fields.

    Returns:
        The token.

    Raises:
        DomainError: The host is not linked, the link expired, or the host did not answer.
    """
    provider = str(state.get("repo_provider") or github.PROVIDER)
    try:
        return connector_secret(ConnectorVault(engine), username, provider).access_token
    except DomainError as error:
        if (outage := refresh_outage(error)) is not None:
            raise outage from error
        raise


def screen_own_tools(
    engine: Any, username: str, chat_id: str, state: WizardState, flag: _TurnAuthoringFlag
) -> list[Any]:
    """Build the tools that move the setup, ask the user and read the run's files.

    Args:
        engine: The database engine.
        username: The chat's owner.
        chat_id: The chat.
        state: The wizard fields.
        flag: The shared flag of the chat's tools.

    Returns:
        The tools, without their gate. A chat in a local folder reads it with the CLI's own tools.
    """
    tools = screen_nav_tools(state, flag) if "wizard_screen" in state else [ask_user_tool(flag)]
    if "wizard_screen" in state or state.get("repository"):
        tools += workspace_tools(
            state,
            flag,
            github_token=partial(repository_token, engine, username, state),
            session_key=chat_id,
            setup_secrets=partial(saved_setup_secrets, engine, username),
            attachments=chat_file_loader(engine, username, chat_id),
            shell=[],
        )
    return tools


def tool_names(state: WizardState) -> set[str]:
    """Name the tools that depend on the wizard fields.

    Args:
        state: The wizard fields.

    Returns:
        The names.
    """
    own = screen_own_tools(None, "", "", WizardState(**state), _TurnAuthoringFlag())
    return screen_tools(tools_for(state), state) | {str(tool.name) for tool in own}


def screen_key(state: WizardState) -> str:
    """Name the tool list of a wizard screen, so that the engine sees when it changes.

    Args:
        state: The wizard fields.

    Returns:
        The key, or an empty text for a chat without a screen.
    """
    if "wizard_screen" not in state:
        return ""
    names = json.dumps([str(state.get("wizard_screen")), *sorted(tool_names(state))])
    return hashlib.sha256(names.encode()).hexdigest()[:12]


def plain_text(text: str) -> str:
    """Make a message unable to look as if it holds Skynet's own block.

    A text that the user pasted could end with a copy of the block. The chat would hide that part, and Skynet
    would think that the agent has its instructions.

    Args:
        text: The message.

    Returns:
        The message with each of the block's tags as plain text.
    """
    return _TAG.sub("&lt;", text)


def as_user(text: str) -> str:
    """Make a message of the user unable to start with the line of a guest, which only T3 writes.

    The user can paste a guest's message. Skynet's block behind it would then count as the guest's own words.

    Args:
        text: The message, without the block.

    Returns:
        The message, with a space in front when it starts with that line.
    """
    return f" {text}" if _GUEST.match(text) else text


def own_text(text: str) -> str:
    """Cut Skynet's own block off a stored message.

    Args:
        text: The message as the engine has it.

    Returns:
        What the user wrote. A message of a guest has no block of Skynet, so it stays whole.
    """
    if _GUEST.match(text):
        return text
    start = text.rfind(_OPEN)
    return text[:start] if start >= 0 and text.endswith(_CLOSE) else text


def typed_text(text: str) -> str:
    """Show a stored message as the user typed it.

    Args:
        text: The message as the engine has it.

    Returns:
        The message without Skynet's block, without an old chat's messages and without the space of ``as_user``.
    """
    own = own_text(text)
    if earlier := _EARLIER.match(own):
        own = own[earlier.end() :]
    return own[1:] if own.startswith(" ") and _GUEST.match(own, 1) else own


def keep_notices(chat_id: str, text: str) -> None:
    """Give the notices of a message that left the queue to the next message of the user.

    Args:
        chat_id: The chat.
        text: The message as the engine had it.
    """
    if found := [match[0] for match in _NOTICES.finditer(text, len(own_text(text)))]:
        _UNTOLD.setdefault(chat_id, []).extend(found)


def _forget_notices(chat_id: str, count: int) -> None:
    """Drop the oldest kept notices of a chat, because a message has them now.

    Args:
        chat_id: The chat.
        count: How many the message has. Newer ones stay.
    """
    del _UNTOLD[chat_id][:count]


def _last_id(snapshot: Mapping[str, Any] | None) -> str | None:
    """Read which instructions the agent has now.

    Args:
        snapshot: The engine's ``ChatSnapshot``, or ``None`` for a new chat.

    Returns:
        The id in the newest block. ``None`` when no message has one, or when a guest wrote a newer block: the
        agent then needs the real instructions again.
    """
    if snapshot is None:
        return None
    sent = [row["text"] for row in snapshot.get("messages", []) if row["role"] == "user"]
    for text in reversed([*sent, *(row["text"] for row in snapshot.get("queued", []))]):
        if _GUEST.match(text):
            if plain_text(text) != text:
                return None
            continue
        start = text.rfind(_OPEN)
        found = _ID.match(text, start + len(_OPEN)) if start >= 0 and text.endswith(_CLOSE) else None
        if found is not None:
            return found[1]
    return None


def _custom_instructions(engine: Any, username: str) -> str:
    """Read the standing instructions that the user wrote in Settings.

    Args:
        engine: The database engine.
        username: The chat's owner.

    Returns:
        The text, or an empty one.
    """
    with Session(engine) as session:
        row = session.get(UserModel, username)
        return (row.agent_instructions if row is not None else None) or ""


def _chat_notes(names: set[str]) -> str:
    """Write the instructions of a chat without a wizard screen.

    Args:
        names: The chat's tools that depend on its wizard fields.

    Returns:
        The instructions.
    """
    computer = {"request_access"} if computer_available(settings.local_state_dir) else set()
    return cli_chat_instructions(names | {"search_docs"} | computer)


def _letters(text: str) -> str:
    """Reduce a text to its letters and digits, because the engine's search removes marks and line breaks.

    Args:
        text: The text.

    Returns:
        The letters.
    """
    return "".join(filter(str.isalnum, text.lower()))


def users_hits(engine: Any, username: str, hits: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Leave out the search hits in the instructions that Skynet put behind the messages.

    Args:
        engine: The database engine.
        username: The user.
        hits: The engine's hits, each with its ``snippet``.

    Returns:
        The other hits.
    """
    texts = [_NO_TOOLS, _chat_notes({"start_optimization"})]
    if engine is not None:
        texts.append(f"{_CUSTOM_INSTRUCTIONS_PROMPT}{_custom_instructions(engine, username)}")
    notes = [_letters(text) for text in texts]

    def own(snippet: str) -> bool:
        """Tell whether a hit is in the instructions.

        Args:
            snippet: The text around the match.

        Returns:
            True when its first letters are theirs.
        """
        start = _letters(snippet)[:_HIT_START]
        return len(start) == _HIT_START and any(start in text for text in notes)

    return [hit for hit in hits if not own(hit["snippet"])]


def with_context(
    engine: Any,
    username: str,
    chat_id: str,
    text: str,
    state: WizardState,
    snapshot: Mapping[str, Any] | None,
    *,
    locale: str | None,
    timezone: str | None,
    has_tools: bool,
    told: list[Callable[[], None]],
) -> str:
    """Put what the agent must know behind a message.

    Args:
        engine: The database engine.
        username: The chat's owner.
        chat_id: The chat.
        text: The message.
        state: The wizard fields of :func:`turn_state`.
        snapshot: The engine's ``ChatSnapshot`` before the message, or ``None`` for a new chat.
        locale: The language of the user's screen; ``None`` for a message that Skynet sends itself.
        timezone: The user's time zone, if it is known.
        has_tools: Whether the chat's CLI takes Skynet's tools.
        told: Gets what takes the notices in the message. The caller calls it when the engine has the message.

    Returns:
        The message to send.
    """
    last = _last_id(snapshot)
    screen = "wizard_screen" in state
    language = _reply_language(locale) if locale else ""
    parts = []
    if screen and has_tools:
        names = tool_names(state)
        signature = screen_signature(
            str(state.get("wizard_screen") or ""),
            language or "the language of the user",
            cloned=bool(state.get("cloned_run")),
            tool_names=names,
            complete=_screen_complete(state),
        )
        parts += [signature.instructions, _SCREEN_NOTE.format(names=", ".join(sorted(names)))]
    elif has_tools:
        parts.append(_chat_notes(tool_names(state)))
    else:
        parts.append(_NO_TOOLS)
    if language:
        parts.append(f"reply_language: {language}")
    if timezone:
        parts.append(f"The user's time zone: {valid_timezone(timezone)}")
    if not screen and (custom := _custom_instructions(engine, username)):
        parts.append(f"{_CUSTOM_INSTRUCTIONS_PROMPT}\n\n{custom}")
    rules = "\n\n".join(parts)
    present = hashlib.sha256(rules.encode()).hexdigest()[:12]
    body = []
    if last is not None and locale is None and not screen:
        # Skynet's own message knows no language, so it keeps the instructions that the agent has.
        present = last
    elif present != last and rules:
        body.append(f"Notes of the app for this chat. They replace its earlier notes.\n\n{rules}")
    if screen or state.get("repository"):
        body.append(f"wizard_state: {json.dumps(screen_snapshot(state), ensure_ascii=False)}")
    room = _MAX_MESSAGE - len(text) - len(_OPEN) - len(_CLOSE) - 100
    block = plain_text("\n\n".join(body))
    if locale is not None and not screen:
        # The notices wait for a message of the user that has room for them.
        taken: list[Callable[[], None]] = []
        notices = job_notices_block(FeedbackTarget(engine, username, chat_id, None), taken)
        notices += command_notices_block(chat_id, taken)
        if kept := list(_UNTOLD.get(chat_id, ())):
            notices = "\n\n".join([*kept, notices])
            taken.append(partial(_forget_notices, chat_id, len(kept)))
        longer = plain_text("\n\n".join([*body, notices.strip()]))
        if notices and len(longer) <= room:
            block = longer
            told += taken
    if not block:
        return text
    if len(block) > room:
        logger.warning("The notes of a chat are too long for the engine, so its message goes without them.")
        return text
    return f'{as_user(text)}{_OPEN}{present}">\n{block}{_CLOSE}'
