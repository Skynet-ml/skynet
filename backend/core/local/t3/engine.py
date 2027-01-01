"""Start, watch and stop the local chat engine process.

The engine is one Node process that this backend starts in local mode. It gets its settings, with a new token each time,
on stdin, and the open pipe keeps it alive: when this process dies, the engine stops by itself. The engine restarts its
own chat server after a crash, so this module starts it again only when the engine process itself ended.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from asyncio.subprocess import PIPE, Process
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import CancelledError
from pathlib import Path
from typing import Any

from core.platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs

from ...config import settings
from .. import cli_secrets, paired_access, wsl_engine
from ..cli_probe import cli_env
from . import accounts, keep_awake, model_lists, new_chat_place, own_modes
from .client import T3Client, T3DisconnectedError, T3EngineError
from .data_guard import DataGuardError, Version, bundle_version, mark_ready, mark_ready_wsl, prepare, prepare_wsl

logger = logging.getLogger(__name__)

# Another start gives the same result for these exit codes of the engine.
_FATAL = {
    76: "The chat engine cannot read its data. A newer version of the app may have changed it.",
    77: "A policy on this computer does not let the chat engine run.",
    78: "Another app already uses the data folder of the chat engine.",
}
# Same name as in ``service_gateway/agents/browser_tools.py`` and in the desktop app.
_BROWSER_FILE = "agent-browser.json"
_POWER_FILE = "host-power.json"
# As in T3: after this many starts in a row that gave no engine, the app goes back to the engine on Windows.
_WSL_STARTS = 12
# The engine itself waits 60 s for its chat server.
_READY_SECONDS = 90.0
# WSL forwards a new port to Windows after a moment.
_REACH_SECONDS = 10.0
_FIRST_WAIT_SECONDS = 1.0
_LONGEST_WAIT_SECONDS = 30.0
# An engine that ran this long was healthy, so the next wait is short again.
_HEALTHY_SECONDS = 60.0
# After a crash of the engine, its chat server notices the loss by itself in about 2 s.
_LEFTOVER_SECONDS = 5.0
# The engine gives the password manager 45 s for one answer.
_SECRET_SECONDS = 60.0
# The Mac app kills the backend 15 s after the stop signal, and uvicorn may use 5 s of it.
_STOP_SECONDS = 8.0


def _connect_env() -> dict[str, str]:
    """Name the public addresses of T3 Connect as T3 reads them.

    Returns:
        The values, or nothing when one is missing. T3 Connect is off then.
    """
    values = {
        "T3CODE_RELAY_URL": settings.t3_connect_relay_url,
        "T3CODE_CLERK_PUBLISHABLE_KEY": settings.t3_connect_clerk_key,
        "T3CODE_CLERK_CLI_OAUTH_CLIENT_ID": settings.t3_connect_client_id,
        "T3CODE_CLERK_JWT_TEMPLATE": settings.t3_connect_jwt_template,
    }
    return values if all(values.values()) else {}


class T3Engine:
    """The one engine process of this backend and the client to it."""

    def __init__(self, t3_options: Mapping[str, Any] | None = None) -> None:
        """Create the engine without a start.

        Args:
            t3_options: More ``t3`` settings for the engine, such as the ``wrapper`` and ``env`` of a test.
        """
        self._t3_options = dict(t3_options or {})
        self._state = "off"
        self._message: str | None = "The chat engine is not started."
        self._client: T3Client | None = None
        self._process: Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._starts_without_ready = 0
        # The event loop of the client, for a caller in another thread.
        self.loop: asyncio.AbstractEventLoop | None = None
        # Gives the addresses and tokens of the chats' tools for the engine's first line. The app sets it.
        self.tool_servers: Callable[[], Awaitable[Mapping[str, Any]]] | None = None

    async def start(self) -> None:
        """Start the engine in the background. It never fails: :meth:`status` tells what is wrong."""
        if self._task is not None:
            return
        self._stopping = False
        self.loop = asyncio.get_running_loop()
        problem = _missing_path()
        if problem is not None:
            self._set("off", problem)
            logger.warning("Chat engine is off: %s", problem)
            return
        self._set("starting", None)
        cli_secrets.connect(self.read_secrets)
        self._task = asyncio.create_task(self._supervise())

    def request_stop(self) -> None:
        """Tell the engine to stop and do not wait. Its open streams end, so they do not hold back the server's stop."""
        self._stopping = True
        if self._process is not None and self._process.stdin is not None:
            self._process.stdin.close()

    async def stop(self) -> None:
        """Stop the engine and wait for its end, for a limited time."""
        task, self._task = self._task, None
        if task is None:
            return
        cli_secrets.connect(None)
        self.request_stop()
        process = self._process
        if process is not None:
            try:
                await asyncio.wait_for(process.wait(), _STOP_SECONDS)
            except TimeoutError:
                # Its chat server sees the end of this process and stops by itself.
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._set("off", "The chat engine is stopped.")

    def status(self) -> dict[str, str | None]:
        """Return the state for the user interface.

        Returns:
            ``{"state": "off" | "starting" | "ready" | "failed", "message": str | None}``.
        """
        return {"state": self._state, "message": self._message}

    def client(self) -> T3Client:
        """Return the client of the running engine. Do not keep it: a restarted engine has a new one.

        Returns:
            The open client.

        Raises:
            T3DisconnectedError: The engine is not ready. ``reason`` is the state.
        """
        if self._client is None:
            message = self._message or "The chat engine starts. Try again in a moment."
            raise T3DisconnectedError("disconnected", message, reason=self._state)
        return self._client

    def read_secrets(self, references: Sequence[Mapping[str, str]], fresh: bool) -> list[str | None]:
        """Let the engine read values from the user's password manager, as T3 does. Never log the answer.

        It waits for an engine that starts. It blocks, so never call it on the event loop of the client.

        Args:
            references: ``{provider, reference}`` for each value.
            fresh: Whether the password manager must answer again.

        Returns:
            The value of each reference, or ``None`` for one that cannot be read.

        Raises:
            OSError: The engine gave no answer.
        """

        async def ask() -> list[dict[str, Any]]:
            """Ask the engine on the loop of its client.

            Returns:
                ``{value, source}`` for each reference.
            """
            async with asyncio.timeout(_SECRET_SECONDS):
                while self._client is None and self._state == "starting":  # noqa: ASYNC110 -- the state has no event
                    await asyncio.sleep(0.1)
                rows = [dict(reference) for reference in references]
                return await self.client().call("secretSources", "read", rows, {"fresh": fresh})

        if self.loop is None or not self.loop.is_running():
            raise OSError("The chat engine is off.")
        answer = asyncio.run_coroutine_threadsafe(ask(), self.loop)
        try:
            # The second limit is for a loop that ends in the meantime.
            return [row["value"] for row in answer.result(_SECRET_SECONDS + 5)]
        except (T3EngineError, TimeoutError, CancelledError) as error:
            answer.cancel()
            raise OSError("The chat engine gave no answer.") from error

    def _set(self, state: str, message: str | None) -> None:
        """Store the state.

        Args:
            state: The new state.
            message: The text for the user, if any.
        """
        self._state = state
        self._message = message

    async def _supervise(self) -> None:
        """Run the engine again each time its process ends, but not after a stop or a fatal exit code."""
        in_wsl = wsl_engine.is_on()
        version = None if in_wsl else await asyncio.to_thread(bundle_version, settings.engine_entry)
        if in_wsl:
            logger.info("Chat engine runs in WSL")
        elif version is None:
            logger.warning("Chat engine has no version, so its data is not protected from an older one")
        else:
            try:
                await asyncio.to_thread(prepare, Path(settings.engine_data_dir), version)
            except DataGuardError as error:
                logger.warning("Chat engine does not start: %s", error)
                self._set("failed", str(error))
                return
        wait = _FIRST_WAIT_SECONDS
        while not self._stopping:
            # The desktop app checked only before its own start, and a policy can come later.
            if in_wsl and await asyncio.to_thread(wsl_engine.is_managed):
                logger.error("Chat engine does not start in WSL: a policy can apply to this computer")
                self._set("failed", _FATAL[77])
                await asyncio.to_thread(wsl_engine.report_failure)
                return
            if self._stopping:
                return
            started = time.monotonic()
            try:
                code = await self._run_once(version)
            except (OSError, ValueError, TimeoutError) as error:
                # Not the text of a ValueError: it can quote a line of the engine.
                logger.warning("Chat engine did not start: %s", type(error).__name__)
                code = None
            except DataGuardError as error:
                logger.warning("Chat engine does not start in WSL: %s", error)
                self._set("failed", str(error))
                await asyncio.to_thread(wsl_engine.report_failure)
                return
            if self._stopping:
                return
            if code in _FATAL:
                logger.error("Chat engine ended with code %s and does not start again", code)
                self._set("failed", _FATAL[code])
                if in_wsl:
                    await asyncio.to_thread(wsl_engine.report_failure)
                return
            if in_wsl and self._starts_without_ready >= _WSL_STARTS:
                logger.error("Chat engine did not start in WSL %s times in a row", _WSL_STARTS)
                self._set("failed", "The chat engine does not start in the Linux system.")
                await asyncio.to_thread(wsl_engine.report_failure)
                return
            if time.monotonic() - started >= _HEALTHY_SECONDS:
                wait = _FIRST_WAIT_SECONDS
            logger.warning("Chat engine ended with code %s; next start in %.0f s", code, wait)
            self._set("starting", "The chat engine stopped. It starts again.")
            await asyncio.sleep(wait)
            wait = min(wait * 2, _LONGEST_WAIT_SECONDS)

    async def _run_once(self, version: Version | None) -> int:
        """Run one engine process to its end.

        Args:
            version: The version of the bundle on this system, if it has one.

        Returns:
            The exit code.

        Raises:
            DataGuardError: The engine in WSL must not open its data.
            OSError: The Linux system did not answer.
            TimeoutError: The engine did not become ready, or Windows does not reach it in WSL.
            ValueError: The engine ended or wrote something else before its ready line.
        """
        self._starts_without_ready += 1
        # It can wait for the login shell of the user.
        env = await asyncio.to_thread(cli_env)
        data_dir = settings.engine_data_dir
        token = secrets.token_urlsafe(32)
        if wsl_engine.is_on():
            version = await asyncio.to_thread(prepare_wsl)
            command = wsl_engine.command()
            # The CLIs get the variables of the Linux system, which only the engine in it knows.
            t3 = {**wsl_engine.t3_options(), "env": _connect_env()}
        else:
            await asyncio.to_thread(os.makedirs, data_dir, mode=0o700, exist_ok=True)
            command = [settings.engine_node, settings.engine_entry]
            t3 = {
                "entry": settings.engine_t3_entry,
                "baseDir": data_dir,
                "nodePath": settings.engine_node,
                "env": {**env, **_connect_env()},
            }
        t3.update(self._t3_options)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=PIPE,
            stdout=PIPE,
            stderr=PIPE,
            # This process's own environment holds Skynet's keys, so the engine gets only the variables for the CLIs.
            env=env,
            **new_group_kwargs(),
        )
        self._process = process
        log = asyncio.create_task(_log_lines(process))
        client: T3Client | None = None
        sync: asyncio.Task[None] | None = None
        try:
            assert process.stdin is not None
            assert process.stdout is not None
            if self._stopping:
                process.stdin.close()
                return await process.wait()
            started_with: dict[str, Any] = {"token": token, "t3": t3}
            if wsl_engine.is_on():
                started_with["inheritEnv"] = True
            else:
                # The engine in WSL cannot reach the app's pages on Windows, so it gets no gateway.
                started_with["web"] = {
                    "pages": settings.app_public_url,
                    "api": f"http://127.0.0.1:{settings.port}",
                    "secret": paired_access.gate.open(),
                }
            if settings.local_state_dir and not wsl_engine.is_on():
                # The desktop app writes the address of its browser there. The agents' tabs then open in that browser.
                started_with["browserFile"] = _app_file(settings.local_state_dir, _BROWSER_FILE)
                # On Windows and Linux only the desktop app knows the lock and the power of the computer.
                started_with["powerFile"] = _app_file(settings.local_state_dir, _POWER_FILE)
            if self.tool_servers is not None:
                # T3 continues a cut turn when it starts, so it must have the addresses of now before that.
                started_with.update(await self.tool_servers())
            process.stdin.write(json.dumps(started_with).encode() + b"\n")
            line = await asyncio.wait_for(process.stdout.readline(), _READY_SECONDS)
            if not line:
                return await process.wait()
            port = _ready_port(line)
            client = T3Client(f"http://127.0.0.1:{port}", token)
            if wsl_engine.is_on():
                await _reach(client)
            self._client = client
            self._starts_without_ready = 0
            self._set("ready", None)
            logger.info("Chat engine is ready")
            if version is not None and wsl_engine.is_on():
                await asyncio.to_thread(mark_ready_wsl, version)
            elif version is not None:
                await asyncio.to_thread(mark_ready, Path(data_dir), version)
            sync = asyncio.create_task(_sync_choices(client))
            return await process.wait()
        finally:
            self._client = None
            paired_access.gate.close()
            if sync is not None:
                sync.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sync
            if client is not None:
                await client.close()
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            await _end_leftovers(process, 0.0 if self._stopping else _LEFTOVER_SECONDS)
            self._process = None
            await log


async def _reach(client: T3Client) -> None:
    """Wait until the engine in WSL answers a call from Windows. Its ready line comes another way.

    Args:
        client: The client of the engine.

    Raises:
        TimeoutError: No call arrived.
    """
    deadline = time.monotonic() + _REACH_SECONDS
    while True:
        try:
            await client.call("threads", "list")
            return
        except T3DisconnectedError as error:
            if time.monotonic() >= deadline:
                logger.warning(
                    "The chat engine runs in WSL, but Windows does not reach it. Check localhostForwarding in .wslconfig."
                )
                raise TimeoutError from error
        except T3EngineError:
            # An error that the engine wrote is an answer too.
            return
        await asyncio.sleep(0.2)


def _ready_port(line: bytes) -> int:
    """Read the port from the engine's ready line.

    Args:
        line: The first line of the engine.

    Returns:
        The port.

    Raises:
        ValueError: The line is something else.
    """
    try:
        return int(json.loads(line)["port"])
    except (KeyError, TypeError) as error:
        raise ValueError("The first line of the chat engine names no port.") from error


def _app_file(state_dir: str, name: str) -> str:
    """Return where the desktop app writes a file for the engine.

    Args:
        state_dir: The folder for the app's local state.
        name: The name of the file.

    Returns:
        The full path. The file can be missing, for example while the app has no browser.
    """
    return str(Path(state_dir).resolve() / name)


async def _sync_choices(client: T3Client) -> None:
    """Give a new engine the user's accounts and sleep switch. A failure leaves the engine ready.

    Args:
        client: The client of the engine that just became ready.
    """
    try:
        await accounts.sync(client)
    except Exception as error:
        # Only the type: the text can name an account.
        logger.warning("The chat engine did not get the accounts: %s", type(error).__name__)
    try:
        await model_lists.sync(client)
    except Exception as error:
        logger.warning("The chat engine did not get the model lists: %s", type(error).__name__)
    try:
        await keep_awake.sync(client)
    except Exception as error:
        logger.warning("The chat engine did not get the sleep switch: %s", type(error).__name__)
    try:
        await own_modes.sync(client)
    except Exception as error:
        logger.warning("The chats did not get their own permission modes: %s", type(error).__name__)
    try:
        await new_chat_place.sync(client)
    except Exception as error:
        # Only the type: the text can name a folder.
        logger.warning("The chat engine did not get the place of new chats: %s", type(error).__name__)


async def _end_leftovers(process: Process, seconds: float) -> None:
    """Wait for the chat server of an ended engine, so that two servers never use one data folder.

    Windows cannot find the processes of an ended parent, so there it does nothing.

    Args:
        process: The engine process, which already ended.
        seconds: The time that its chat server gets to end by itself before the kill.
    """
    if IS_WINDOWS:
        return
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.killpg(process.pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        await asyncio.sleep(0.1)
    kill_tree(process)


async def _log_lines(process: Process) -> None:
    """Copy the messages of the engine to the log. A full pipe would stop the engine.

    Args:
        process: The engine process.
    """
    assert process.stderr is not None
    while chunk := await process.stderr.read(65536):
        for line in chunk.decode(errors="replace").splitlines():
            logger.info("%s", line)


def _missing_path() -> str | None:
    """Check the paths that the desktop app gives.

    Returns:
        The problem, or ``None`` when the engine can start.
    """
    if wsl_engine.is_on():
        return None
    paths = {
        "SKYNET_ENGINE_NODE": settings.engine_node,
        "SKYNET_ENGINE_ENTRY": settings.engine_entry,
        "SKYNET_ENGINE_T3_ENTRY": settings.engine_t3_entry,
    }
    for name, path in {**paths, "SKYNET_ENGINE_DATA_DIR": settings.engine_data_dir}.items():
        if not path:
            return f"The chat engine is not part of this app: {name} is not set."
        if name in paths and not Path(path).is_file():
            return f"The chat engine is not complete: the file of {name} does not exist."
    return None


_engine = T3Engine()


def get_engine() -> T3Engine:
    """Return the one engine of this backend.

    Returns:
        The engine, also when it is off.
    """
    return _engine
