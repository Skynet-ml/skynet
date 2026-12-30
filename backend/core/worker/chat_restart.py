"""Continue the local chats' turns that a restart of the app cut short.

Each turn that a person started leaves a small journal file while it runs. A turn that ends removes its
file, also when the user stopped it. So a file that is there when the app starts names a turn that a crash,
an update or a quit cut. The app then sends one message to that chat, and the CLI resumes its own session.
A usage limit ends a turn as any other error does, so it is never continued here. When the turn cannot start
again, the chat gets one error notice, and the user sends the next message.

The router tells this module about each turn and gives it its turn start (:attr:`RestartContinuer.start_turn`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import anyio
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..api.routers.agent_history import ACTIVITY_APPROVAL, ACTIVITY_QUESTION, turn_may_run
from ..config import settings
from ..i18n import request_locale, t_locale
from ..local.chat_providers import registry
from ..local.cli_accounts import AccountError
from ..local.t3.client import T3DisconnectedError
from ..local.t3.engine import get_engine
from ..safe_paths import replace_file
from ..service_gateway.agents.attachment_sandbox import local_workspace
from ..service_gateway.agents.chat_stop import TurnCause, TurnEnd, stoppable_turn
from ..service_gateway.agents.cli_turn import CLI_SESSION_FILE, read_cli_file
from ..storage.models import AgentConversationModel, AgentMessageModel
from .chat_schedule_runner import BUSY_CODE, TurnResponse

logger = logging.getLogger(__name__)

CONTINUE_PROMPT = (
    "Continue where you left off. Your last turn was cut short, so a command or other action it started may have "
    "finished or may still be running. Before you repeat one that changes state, confirm it did not take effect and "
    "is not still running; if you cannot tell, say so instead of repeating it."
)
# A turn that itself crashes the app must not restart it for ever.
MAX_CHAIN = 3
CHAIN_SECONDS = 5 * 60
# A chat looks busy until the last heartbeat of its cut turn is stale, so the pass asks again for this long.
WAIT_SECONDS = 150.0
POLL_SECONDS = 5.0
# The first start of a new version can be slow, but an engine that crashes at each start stays "starting" for ever.
ENGINE_WAIT_SECONDS = 300.0
ENGINE_OFF = "agent.restart.engine_off"
ACCOUNT_REMOVED = "agent.restart.account_removed"
NOT_CONTINUED = "agent.restart.failed"
SETTINGS_FILE = "chat-restart.json"
JOURNAL_FOLDER = "running-turns"
# The choices of the cut turn. Its text, files and one-time answers are not among them.
KEPT_OPTIONS = (
    "trust_mode",
    "code_mode",
    "prompt_suggestions",
    "command_sandbox",
    "chat_allowed_tools",
    "locale",
    "model",
    "reasoning_effort",
    "model_options",
    "fast_mode",
    "ultrafast_mode",
    "interaction_mode",
    "timezone",
    "cli_account",
    "subagent_accounts",
)


@dataclass(frozen=True)
class RunningTurn:
    """One turn in the journal. ``chain`` holds the times at which the app continued this work before."""

    conversation_id: str
    username: str
    message_id: int
    options: dict[str, Any]
    chain: list[float] = field(default_factory=list)


StartTurn = Callable[[RunningTurn, str], Awaitable[TurnResponse]]


def _write(path: Path, value: Any) -> None:
    """Replace a JSON file at once, readable only by the user.

    Args:
        path: The file.
        value: What it holds.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_name(f".{path.name}.{uuid4().hex}")
    try:
        with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
            json.dump(value, file)
        replace_file(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def is_enabled() -> bool:
    """Tell whether the app continues cut turns.

    Returns:
        The user's choice; True when the user made none.
    """
    try:
        stored = json.loads((Path(settings.local_state_dir) / SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not isinstance(stored, dict) or stored.get("enabled") is not False


def set_enabled(enabled: bool) -> None:
    """Store whether the app continues cut turns.

    Args:
        enabled: The user's choice.
    """
    _write(Path(settings.local_state_dir) / SETTINGS_FILE, {"enabled": enabled})


def _journal() -> Path:
    """Return the journal's folder.

    Returns:
        The folder, which may not exist yet.
    """
    return Path(settings.local_state_dir) / JOURNAL_FOLDER


def _entry(conversation_id: str) -> Path:
    """Return the journal file of a chat.

    Args:
        conversation_id: The chat.

    Returns:
        The path. Its name is a hash, so an id never forms a path.
    """
    return _journal() / f"{hashlib.sha256(conversation_id.encode()).hexdigest()}.json"


def _read(path: Path) -> RunningTurn | None:
    """Read one journal file.

    Args:
        path: The file.

    Returns:
        The turn, or ``None`` for a file that this version cannot use.
    """
    try:
        turn = RunningTurn(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None
    valid = (
        isinstance(turn.conversation_id, str)
        and isinstance(turn.username, str)
        and isinstance(turn.message_id, int)
        and isinstance(turn.options, dict)
        and isinstance(turn.chain, list)
        and all(isinstance(at, int | float) for at in turn.chain)
    )
    return turn if valid else None


def _failure(error: Exception) -> str | None:
    """Choose the text for a cut turn that did not start again.

    Args:
        error: What the start of the turn raised.

    Returns:
        The message key, or ``None`` when another turn of the chat runs.
    """
    if isinstance(error, DomainError) and error.code == BUSY_CODE:
        # The router also answers "busy" for an engine that restarts at this moment.
        return ENGINE_OFF if get_engine().status()["state"] == "starting" else None
    if isinstance(error, T3DisconnectedError):
        return ENGINE_OFF
    if isinstance(error.__cause__, AccountError) and error.__cause__.reason == "removed":
        return ACCOUNT_REMOVED
    return NOT_CONTINUED


def _newest_message(session: Session, conversation_id: str) -> int | None:
    """Read the id of the user's newest message.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.

    Returns:
        The id, or ``None`` for a chat without one.
    """
    return session.scalar(
        select(AgentMessageModel.id)
        .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "user")
        .order_by(AgentMessageModel.id.desc())
        .limit(1)
    )


class RestartContinuer:
    """Keep the journal of the running turns, and continue the cut ones once after a start."""

    def __init__(self, engine: Engine | None) -> None:
        """Start idle.

        Args:
            engine: The chat database.
        """
        self.start_turn: StartTurn | None = None
        self._engine = engine
        self._task: asyncio.Task[None] | None = None
        self._ends: set[TurnEnd] = set()
        self._chains: dict[str, list[float]] = {}

    def note_start(self, conversation_id: str, username: str, message_id: int, options: Mapping[str, Any]) -> None:
        """Write a turn to the journal. Blocking; never raises, because the turn runs also without a journal.

        Args:
            conversation_id: The chat.
            username: Its owner, who sent the message.
            message_id: The stored user message of the turn.
            options: The request's fields. Only :data:`KEPT_OPTIONS` are kept.
        """
        turn = RunningTurn(
            conversation_id,
            username,
            message_id,
            {key: options[key] for key in KEPT_OPTIONS if key in options},
            self._chains.pop(conversation_id, []),
        )
        try:
            _write(_entry(conversation_id), asdict(turn))
        except (OSError, TypeError, ValueError):
            logger.warning("Could not note a running chat turn", exc_info=True)

    def note_end(self, conversation_id: str, cause: TurnCause | None, *, waiting: bool = False) -> None:
        """Remove a turn from the journal, unless the app's own stop cut its work. Blocking; never raises.

        Args:
            conversation_id: The chat.
            cause: Why the turn ended; ``None`` for a complete turn.
            waiting: Whether the turn waited for an approval or an answer of the user.
        """
        if cause == "app_closed" and not waiting:
            return
        with contextlib.suppress(OSError):
            _entry(conversation_id).unlink(missing_ok=True)

    def start(self) -> None:
        """Look once for cut turns, on the running loop. Turns that start later are not among them."""
        if self.start_turn is None or self._engine is None:
            return
        cut = sorted(_journal().glob("*.json"))
        if cut:
            self._task = asyncio.create_task(self._run(cut))

    async def stop(self) -> None:
        """End the turns that this object started, and wait until each one saved its reply."""
        if self._task is None or self._task.done():
            return
        for end in self._ends:
            end.record("app_closed")
        self._task.cancel()
        while not self._task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({self._task})

    async def _run(self, cut: list[Path]) -> None:
        """Continue the cut turns side by side.

        Args:
            cut: Their journal files.
        """
        async with anyio.create_task_group() as group:
            for path in cut:
                group.start_soon(self._continue, path)

    async def _continue(self, path: Path) -> None:
        """Continue one turn when every guard agrees; never raise.

        Args:
            path: Its journal file.
        """
        try:
            turn = await asyncio.to_thread(_read, path)
            ready = turn is not None and await self._wait_until_free(turn, path)
            engine_starts = False
            if turn is not None and ready:
                # Before the claim, so a quit during the wait leaves the turn for the next start.
                engine_starts = await self._engine_still_starts()
                # The user can write in the chat during the wait.
                ready = await asyncio.to_thread(self._state, turn, path) == "ready"
            # Removed first: a turn that crashes the app at its start is not started again.
            if turn is None or not await asyncio.to_thread(self._claim, turn, path) or not ready:
                return
            if engine_starts:
                logger.warning("A cut chat turn could not be continued: the chat engine still starts")
                await asyncio.to_thread(self._tell, turn, ENGINE_OFF)
                return
            assert self.start_turn is not None
            self._chains[turn.conversation_id] = [*self._recent(turn), time.time()]
            try:
                try:
                    response = await self.start_turn(turn, CONTINUE_PROMPT)
                except Exception as error:
                    if key := _failure(error):
                        await asyncio.to_thread(self._tell, turn, key)
                    raise
                # A turn that started shows its own errors.
                await self._drain(response)
            finally:
                self._chains.pop(turn.conversation_id, None)
        except DomainError as error:
            logger.info("A cut chat turn was not continued: %s", error.code)
        except Exception as error:
            # Without the error's text, which can hold the user's words.
            logger.warning("A cut chat turn could not be continued: %s", type(error).__name__)

    def _tell(self, turn: RunningTurn, key: str) -> None:
        """Show in the chat that its cut turn does not continue, as a failed turn shows its error.

        Args:
            turn: The cut turn, whose journal file is gone, so this happens once.
            key: The message key.
        """
        now = datetime.now(UTC)
        message = t_locale(request_locale(turn.options.get("locale")), key)
        notice = {"level": "error", "kind": "error", "message": message, "at": int(now.timestamp() * 1000)}
        with Session(self._engine) as session:
            # Locked like a turn's write, chat first.
            chat = session.get(AgentConversationModel, turn.conversation_id, with_for_update={"key_share": True})
            if chat is None or _newest_message(session, turn.conversation_id) != turn.message_id:
                return
            session.add(
                AgentMessageModel(
                    conversation_id=turn.conversation_id,
                    role="assistant",
                    content="",
                    router_metadata={"notices": [notice]},
                )
            )
            chat.updated_at = cast(Any, now)
            session.commit()

    @staticmethod
    async def _engine_still_starts() -> bool:
        """Wait while the chat engine starts.

        Returns:
            Whether it still starts after the longest wait.
        """
        until = time.monotonic() + ENGINE_WAIT_SECONDS
        while get_engine().status()["state"] == "starting":
            if time.monotonic() >= until:
                return True
            await asyncio.sleep(POLL_SECONDS)
        return False

    async def _drain(self, response: TurnResponse) -> None:
        """Read a turn's stream to its end.

        Args:
            response: The turn.
        """
        self._ends.add(response.turn_end)
        try:
            with stoppable_turn(response.conversation_id, response.turn_end):
                async for _ in response.body_iterator:
                    pass
        finally:
            self._ends.discard(response.turn_end)
            with anyio.CancelScope(shield=True):
                await response.close()

    async def _wait_until_free(self, turn: RunningTurn, path: Path) -> bool:
        """Wait until the chat no longer looks busy with the cut turn.

        Args:
            turn: The cut turn.
            path: Its journal file.

        Returns:
            Whether the turn may be continued now.
        """
        until = time.monotonic() + WAIT_SECONDS
        while True:
            state = await asyncio.to_thread(self._state, turn, path)
            if state != "busy":
                return state == "ready"
            if time.monotonic() >= until:
                return False
            await asyncio.sleep(POLL_SECONDS)

    @staticmethod
    def _claim(turn: RunningTurn, path: Path) -> bool:
        """Remove the cut turn's file, unless a newer turn of the chat wrote it again.

        Args:
            turn: The cut turn.
            path: Its journal file.

        Returns:
            Whether the file was still this turn's.
        """
        if _read(path) != turn:
            return False
        try:
            path.unlink()
        except OSError:
            return False
        return True

    @staticmethod
    def _recent(turn: RunningTurn) -> list[float]:
        """Return the latest times at which the app continued this work.

        Args:
            turn: The cut turn.

        Returns:
            The times inside the window of the loop guard.
        """
        return [at for at in turn.chain if time.time() - at < CHAIN_SECONDS]

    def _state(self, turn: RunningTurn, path: Path) -> str:
        """Check the guards of one cut turn.

        Args:
            turn: The cut turn.
            path: Its journal file.

        Returns:
            ``ready``, ``busy`` while the last heartbeat is fresh, or ``no`` for a turn that must stay cut.
        """
        if not is_enabled() or len(self._recent(turn)) >= MAX_CHAIN or _read(path) != turn:
            return "no"
        picked = registry.resolve(turn.options.get("model"))
        session_file = read_cli_file(local_workspace(turn.conversation_id) / CLI_SESSION_FILE) or {}
        if picked is None or not session_file.get("resume_id") or session_file.get("provider") != picked[0].provider_id:
            return "no"
        with Session(self._engine) as session:
            chat = session.get(AgentConversationModel, turn.conversation_id)
            if chat is None or chat.username != turn.username or chat.archived_at is not None:
                return "no"
            if chat.activity in (ACTIVITY_APPROVAL, ACTIVITY_QUESTION):
                return "no"
            if _newest_message(session, turn.conversation_id) != turn.message_id:
                return "no"
            return "busy" if turn_may_run(chat) else "ready"
