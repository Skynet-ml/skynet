"""Send the usage data of the local chats to Skynet's own receiver, when the user turned that on.

The rules come from T3 Code's ``AnalyticsService`` (MIT License, Copyright (c) 2026 T3 Tools Inc.): a fixed list of
fields, a random id for this computer that is made only when something goes out, and no data above the user's level.
T3's own sender stays off, and its address is never used: the receiver is ``APP_DATA_RECEIVER_URL``. Without that
address nothing is collected and nothing leaves the computer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import re
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from ...async_tasks import log_failure
from ...config import settings
from .accounts import provider_of
from .client import T3EngineError
from .engine import get_engine

logger = logging.getLogger(__name__)

Level = Literal["off", "minimal", "full"]
LEVELS: tuple[Level, ...] = ("off", "minimal", "full")

_BATCH = 20
_MAX_WAITING = 1000
_MAX_TURNS = 1000
_FLUSH_SECONDS = 10.0
_SEND_SECONDS = 10.0
_LAST_FLUSH_SECONDS = 1.0
_FIRST_RETRY_SECONDS = 2.0
_MAX_RETRY_SECONDS = 300.0
_MAX_AGE_SECONDS = 30 * 60.0
# The receiver will never take these, so a second try is of no use.
_REFUSED = frozenset({400, 401, 413, 422})

# The engine names only the models of a vendor's own list. This is the last check of what it answers.
_SAFE_MODEL = re.compile(r"(?!custom:)[A-Za-z0-9][A-Za-z0-9._:-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9._:-]{0,63})?")
# The form that T3 allows for the code of an error.
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_STATUS = {"done": "completed", "error": "failed", "turn_end": "interrupted"}
_NUMBERS = ("duration_ms", "input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")


@dataclass(frozen=True)
class _Event:
    """One finished turn. ``extra`` goes out only while the level is ``full``; the account and the model never do."""

    at: float
    account: str
    model: str
    properties: dict[str, Any]
    extra: dict[str, Any]


def receiver() -> str | None:
    """Return the host that gets the data.

    Returns:
        The host, or ``None`` when this app has no receiver.
    """
    return urlsplit(settings.data_receiver_url).netloc or None


async def _policy_allows() -> bool:
    """Ask the engine whether the policy of this computer allows usage data.

    Returns:
        Whether it does. ``False`` when the policy cannot be read.
    """
    try:
        policy = await get_engine().client().call("managedPolicy", "get")
    except T3EngineError:
        return False
    return ((policy or {}).get("limits") or {}).get("telemetry") is not False


async def _public_name(account: str, model: str) -> str:
    """Ask the engine for the name of a model that may leave the computer.

    Args:
        account: The engine's account id.
        model: The model of a turn. The user can have made its name.

    Returns:
        The name in the vendor's own list, else ``custom:`` and the CLI. The same when the list cannot be read.
    """
    private = f"custom:{provider_of(account) or 'unknown'}"
    try:
        name = await get_engine().client().call("models", "publicName", account, model)
    except T3EngineError:
        return private
    return name if isinstance(name, str) and _SAFE_MODEL.fullmatch(name) else private


def _turn(account: str, frame: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Pick the fields of a finished turn. The text of an error never leaves the engine's frame.

    Args:
        account: The engine's account id. It can hold the user's words, so only its CLI goes out.
        frame: The last frame of the turn.

    Returns:
        The fields of the basic level, and the ones that only ``full`` adds.
    """
    data = frame.get("data") or {}
    stats = data.get("stats") or {}
    numbers = {name: stats.get(name) for name in _NUMBERS}
    basic = {
        "provider": provider_of(account) or "unknown",
        "status": _STATUS[str(frame["event"])],
        **{
            name: value
            for name, value in numbers.items()
            if isinstance(value, int | float) and not isinstance(value, bool)
        },
    }
    code = str(data.get("code") or "")
    return basic, {"error_code": code} if _CODE.fullmatch(code) else {}


class UsageData:
    """The user's level, the turns that wait, and the task that sends them. It lives on the event loop."""

    def __init__(
        self,
        policy_allows: Callable[[], Awaitable[bool]] = _policy_allows,
        public_name: Callable[[str, str], Awaitable[str]] = _public_name,
    ) -> None:
        """Start with nothing to send.

        Args:
            policy_allows: Asks whether the policy of this computer allows usage data.
            public_name: Asks for the name of an account's model that may leave the computer.
        """
        self._policy_allows = policy_allows
        self._public_name = public_name
        self._waiting: deque[_Event] = deque(maxlen=_MAX_WAITING)
        self._turns: OrderedDict[str, None] = OrderedDict()
        self._task: asyncio.Task[None] | None = None
        self._retry = _FIRST_RETRY_SECONDS

    def _path(self) -> Path | None:
        """Return the file with the level and the id of this computer.

        Returns:
            The path, or ``None`` when the app has no state folder.
        """
        return Path(settings.local_state_dir).absolute() / "usage-data.json" if settings.local_state_dir else None

    def _read(self) -> dict[str, Any]:
        """Read the state file.

        Returns:
            Its content; empty when it is missing or not valid.
        """
        path = self._path()
        try:
            state = json.loads(path.read_text(encoding="utf-8")) if path else {}
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    def _write(self, state: Mapping[str, Any]) -> None:
        """Replace the state file.

        Args:
            state: The new content.

        Raises:
            OSError: The app has no state folder, or the file cannot be written.
        """
        path = self._path()
        if path is None:
            raise OSError("the app has no state folder")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps(state), encoding="utf-8")
        new.replace(path)

    def level(self) -> Level:
        """Return the user's level.

        Returns:
            The level. ``off`` until the user picks another one, and always without a receiver.
        """
        saved = self._read().get("level")
        return next((level for level in LEVELS if level == saved), "off") if receiver() else "off"

    def set_level(self, level: Level) -> None:
        """Store the user's level. ``off`` also drops the turns that wait, and the id of this computer.

        Args:
            level: The new level.

        Raises:
            OSError: The level cannot be stored.
        """
        if level == "off":
            self._waiting.clear()
            self._write({"level": level})
            return
        if level == "minimal":
            self._waiting = deque((replace(event, extra={}) for event in self._waiting), _MAX_WAITING)
        self._write({**self._read(), "level": level})

    def record(self, turn_id: str, account: str, model: str, frame: Mapping[str, Any]) -> None:
        """Keep a finished turn until the next send. A turn counts one time, also when two windows show it.

        Args:
            turn_id: The engine's id of the turn. It never goes out.
            account: The engine's account id.
            model: The model of the chat.
            frame: One frame of the turn. Only a last frame counts.
        """
        if frame.get("event") not in _STATUS or turn_id in self._turns:
            return
        level = self.level()
        if level == "off":
            return
        self._turns[turn_id] = None
        if len(self._turns) > _MAX_TURNS:
            self._turns.popitem(last=False)
        basic, extra = _turn(account, frame)
        used = str((frame.get("data") or {}).get("model") or model)
        self._waiting.append(_Event(time.time(), account, used, basic, extra if level == "full" else {}))

    async def flush(self) -> bool:
        """Send the turns that wait, when the level and the policy allow it.

        Returns:
            Whether the receiver could be reached. A turn that it did not take waits for the next flush.
        """
        while self._waiting:
            if not await self._policy_allows():
                self._waiting.clear()
                break
            asked = list(self._waiting)[:_BATCH]
            names = {(e.account, e.model): await self._public_name(e.account, e.model) for e in asked}
            # Read after the wait: the user can lower the level at any time.
            level = self.level()
            if level == "off":
                self._waiting.clear()
                break
            batch = [self._waiting.popleft() for _ in range(min(len(asked), len(self._waiting)))]
            if await self._send(batch, level, names):
                continue
            # The user can turn it off while the batch is out.
            if self.level() != "off":
                fresh = [event for event in batch if time.time() - event.at < _MAX_AGE_SECONDS]
                room = _MAX_WAITING - len(self._waiting)
                self._waiting.extendleft(reversed(fresh[-room:] if room else []))
            return False
        return True

    async def _send(self, batch: list[_Event], level: Level, names: Mapping[tuple[str, str], str]) -> bool:
        """Send one batch in the form of Skynet's hosted route for events.

        Args:
            batch: The turns.
            level: The level now.
            names: The public name of each account's model.

        Returns:
            Whether the batch is done with: the receiver took it, or will never take it.
        """
        state = self._read()
        computer = state.get("computer")
        if not isinstance(computer, str):
            computer = str(uuid.uuid4())
            try:
                self._write({**state, "computer": computer})
            except OSError:
                return False
        body = {
            "anonymous_id": computer,
            "events": [
                {
                    "name": "local_turn_completed",
                    "ts": int(event.at * 1000),
                    "properties": {
                        **event.properties,
                        "model": names.get((event.account, event.model), "custom:unknown"),
                        **(event.extra if level == "full" else {}),
                    },
                }
                for event in batch
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=_SEND_SECONDS) as http:
                answer = await http.post(f"{settings.data_receiver_url}/telemetry/events", json=body)
        except httpx.HTTPError as error:
            logger.info("The usage data did not go out: %s", type(error).__name__)
            return False
        if not answer.is_success:
            logger.info("The receiver of the usage data answered %s", answer.status_code)
        return answer.is_success or answer.status_code in _REFUSED

    def start(self) -> None:
        """Start the task that sends, on the running event loop. Without a receiver there is no task."""
        if receiver():
            self._task = asyncio.create_task(self._run())
            self._task.add_done_callback(log_failure)

    async def stop(self) -> None:
        """Stop the task, and send what waits when that takes a moment only."""
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.flush(), _LAST_FLUSH_SECONDS)

    async def _run(self) -> None:
        """Send every ten seconds. After a failure, wait longer each time, half of it by chance."""
        while True:
            await asyncio.sleep(_FLUSH_SECONDS)
            while not await self.flush():
                await asyncio.sleep(self._retry * random.uniform(0.5, 1))
                self._retry = min(self._retry * 2, _MAX_RETRY_SECONDS)
            self._retry = _FIRST_RETRY_SECONDS

    @contextlib.asynccontextmanager
    async def watched(
        self, opened: AbstractAsyncContextManager[AsyncIterator[dict[str, Any]]]
    ) -> AsyncGenerator[AsyncIterator[dict[str, Any]], None]:
        """Follow a chat as before, and keep the turns that end.

        Args:
            opened: The stream of the chat, not yet open.

        Yields:
            The same updates.
        """
        async with opened as updates:
            yield self._watch(updates)

    async def _watch(self, updates: AsyncIterator[dict[str, Any]]) -> AsyncGenerator[dict[str, Any], None]:
        """Pass each update on. Only a live frame counts: the turns of a snapshot are old.

        Args:
            updates: The updates of one chat.

        Yields:
            The same updates.
        """
        choice: Mapping[str, Any] = {}
        # The user can change the model during a turn, and a turn that fails or stops does not name its own.
        running: dict[str, Mapping[str, Any]] = {}
        async for update in updates:
            if update.get("type") in ("snapshot", "chat"):
                choice = ((update.get("snapshot") or {}).get("chat") or {}).get("model") or {}
            elif update.get("type") == "frame" and update.get("turnId"):
                turn_id, frame = str(update["turnId"]), update.get("frame") or {}
                used = running.setdefault(turn_id, choice)
                self.record(turn_id, str(used.get("account") or ""), str(used.get("model") or ""), frame)
                if frame.get("event") == "turn_end":
                    del running[turn_id]
            yield update


_usage_data = UsageData()


def get_usage_data() -> UsageData:
    """Return the one sender of this backend.

    Returns:
        The sender, also when it is off.
    """
    return _usage_data
