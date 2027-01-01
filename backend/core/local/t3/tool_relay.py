"""Serve Skynet's own tools to an engine in WSL, over the connection that Skynet already has to that engine.

A CLI in the Linux system cannot reach a loopback address of Windows, and another address would open the tools to the
network. So the engine listens on the loopback of the Linux system and gives each request to this process. The same
application as on Windows answers it, with the same check of the chat's token.
"""

import asyncio
import logging
from base64 import b64decode, b64encode
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import unquote

from starlette.types import ASGIApp, Message

from .client import T3Client, T3EngineError

logger = logging.getLogger(__name__)

# The engine takes 1 MiB in one call, and base64 adds a third.
_PART_BYTES = 512 * 1024


class _Request:
    """One request of a CLI, as an ASGI application sees it."""

    def __init__(self, client: T3Client, session_id: str, value: Mapping[str, Any]) -> None:
        """Note the request.

        Args:
            client: The engine's client.
            session_id: The open relay.
            value: The engine's ``request`` event.
        """
        self._client, self._session_id, self._value = client, session_id, value
        self._body_read = False
        self._started = False
        self.gone = asyncio.Event()

    async def receive(self) -> Message:
        """Give the body, and then wait for the CLI to go away.

        Returns:
            The ASGI message.
        """
        if not self._body_read:
            self._body_read = True
            return {"type": "http.request", "body": b64decode(self._value["body"]), "more_body": False}
        await self.gone.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: Message) -> None:
        """Send one part of the answer. After the CLI went away this does nothing, as in uvicorn.

        Args:
            message: The ASGI message.
        """
        if message["type"] == "http.response.start":
            self._started = True
            headers = [[name.decode("latin-1"), value.decode("latin-1")] for name, value in message.get("headers", [])]
            await self._answer({"status": message["status"], "headers": headers})
            return
        body, last = message.get("body", b""), not message.get("more_body", False)
        for start in range(0, max(len(body), 1), _PART_BYTES):
            part = body[start : start + _PART_BYTES]
            await self._answer({"data": b64encode(part).decode(), "end": last and start + _PART_BYTES >= len(body)})
        if last:
            self.gone.set()

    async def _answer(self, part: dict[str, Any]) -> None:
        """Give one part to the engine.

        Args:
            part: The part without the request's id.
        """
        if self.gone.is_set():
            return
        try:
            await self._client.call_session(self._session_id, "answer", {"id": self._value["id"], **part})
        except T3EngineError:
            self.gone.set()

    async def run(self, app: ASGIApp) -> None:
        """Let the application answer the request.

        Args:
            app: The application.
        """
        path, _, query = str(self._value["path"]).partition("?")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": self._value["method"],
            "scheme": "http",
            "path": unquote(path),
            "raw_path": path.encode("latin-1", "replace"),
            "query_string": query.encode("latin-1", "replace"),
            "root_path": "",
            "headers": [
                (name.encode("latin-1", "replace"), value.encode("latin-1", "replace"))
                for name, value in self._value["headers"]
            ],
            "client": None,
            "server": None,
        }
        try:
            await app(scope, self.receive, self.send)
        except Exception:
            logger.exception("A tool request of the engine in WSL failed")
            if not self._started:
                await self._answer({"status": 500})
            await self._answer({"end": True})


async def relay(client: T3Client, app: ASGIApp, port: int, listening: Callable[[int], None]) -> None:
    """Answer the requests of the CLIs until the engine ends.

    Args:
        client: The engine's client.
        app: The application that answers.
        port: The wanted port in the Linux system; 0 for any.
        listening: Gets the port that the engine took.

    Raises:
        T3EngineError: The engine does not answer, or the connection broke.
    """
    requests: dict[str, _Request] = {}
    tasks: set[asyncio.Task[None]] = set()
    try:
        async with client.open_session("toolRelay", "open", {"port": port}) as lines:
            session_id = ""
            async for line in lines:
                if line["type"] == "session":
                    session_id = line["id"]
                    continue
                event = line["value"]
                if event["type"] == "listening":
                    listening(event["port"])
                elif event["type"] == "gone":
                    if (left := requests.get(event["id"])) is not None:
                        left.gone.set()
                else:
                    request = requests[event["id"]] = _Request(client, session_id, event)
                    task = asyncio.create_task(request.run(app))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                    task.add_done_callback(lambda _task, name=event["id"]: requests.pop(name, None))
    finally:
        for request in requests.values():
            request.gone.set()
        running = set(tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
