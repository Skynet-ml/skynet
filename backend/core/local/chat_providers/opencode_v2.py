"""Speak the HTTP API of OpenCode 2 for ``opencode.OpenCodeSession``.

OpenCode 2 serves its API under ``/api`` and its web page on every other path,
so the OpenCode 1 routes answer with HTML. The process, the sign-in and the
meaning of a turn stay the same. This module holds only what differs: the
routes, and a translation of the new events into the OpenCode 1 events that
the session already maps.

The routes and the event envelope come from a live 2.6.6 server. The turn
events come from its OpenAPI document and its source at the tag ``v2.6.6``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from core.local.chat_providers.base import LIST_READY_SECONDS, BackgroundEnded, BackgroundOutcome

EVENTS_PATH = "/api/event"
_POLL_SECONDS = 0.3
_POLL_TRIES = 30
_READ_TIMEOUT_SECONDS = 10.0
# The age at which a server that does not list its plugins counts as loaded.
_LOADED_SECONDS = 8.0
# A server that connected can still take a moment to list its commands.
_QUIET_SECONDS = 1.5
# The most messages that the server gives in one page.
_PAGE_SIZE = 200
# Marks Skynet's note for a command in the stored messages; the model does not see it.
_NOTE_KEY = "skynetCommandNote"
# The agent of each session before its plan turn. Each turn is a new process, so this outlives the chat session.
_BEFORE_PLAN: dict[str, str] = {}
# OpenCode 2 renamed these tools; a permission's action is the tool's name.
_ACTIONS = {"bash": "shell", "task": "subagent"}
_JOB_OUTCOMES: dict[str, BackgroundOutcome] = {
    "completed": "completed",
    "error": "failed",
    "cancelled": "cancelled",
}

Call = Callable[..., Awaitable[Any]]


def _variants(entry: dict[str, Any]) -> list[str]:
    """Read the efforts of a model.

    Args:
        entry: The model's entry.

    Returns:
        The variant ids.
    """
    return [variant["id"] for variant in entry.get("variants") or []]


class OpenCodeV2:
    """The routes and the event translation of one OpenCode 2 server."""

    def __init__(self, call: Call, code_mode: bool = False, started: float | None = None) -> None:
        """Prepare the state of one turn.

        Args:
            call: Sends one request: ``call(method, path, body=None, *, wait=False, query=None)``.
            code_mode: Whether Skynet's code mode switch is on; only then a moved script is background work.
            started: The ``time.monotonic()`` of the server's start, or ``None`` for now.
        """
        self._call = call
        self._code_mode = code_mode
        self._started = time.monotonic() if started is None else started
        self._loaded = False
        self._session_id = ""
        self._admitted_at = 0.0
        self._ended = False
        self._tools: dict[str, dict[str, Any]] = {}
        # A model can use a call id again in a later message. The scoped id of each call, by its session and raw id.
        self._scoped: dict[tuple[str, str], str] = {}
        # The calls that OpenCode can move to the background now, and whether a steer waits for them.
        self._movable: set[str] = set()
        self._steered = False
        self._exits: dict[str, int] = {}
        # Background work: the shell or child session id -> the call that started it.
        self._open: dict[str, str] = {}
        # A fast command can end before the result of the call that started it arrives.
        self._early: dict[str, dict[str, Any]] = {}
        self._asked_by: dict[str, str] = {}
        # The session and its subagents.
        self._family: set[str] = set()

    def _is_last_read(self) -> bool:
        """Tell whether the server is so old that a list counts as full, whatever it still loads.

        Returns:
            Whether the limit passed.
        """
        return time.monotonic() - self._started >= LIST_READY_SECONDS

    async def _has_loaded(self) -> bool:
        """Tell whether the server loaded the user's config.

        Until then it answers every route, with built-in entries only. Its list of plugins stays empty for that
        time, and then holds all of them.

        Returns:
            Whether the config is loaded.
        """
        if not self._loaded:
            try:
                # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
                async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                    listed = await self._call("GET", "/api/plugin")
                self._loaded = bool(listed["data"])
            except TimeoutError:
                return False
            except RuntimeError:
                # An ``OpenCodeError``: a server without this route.
                self._loaded = time.monotonic() - self._started >= _LOADED_SECONDS
        return self._loaded

    async def models(self, wanted: str = "", variant: str = "") -> list[dict[str, Any]]:
        """Read the usable chat models.

        A new server first gives no models, then for a moment every model that it knows, and only then the ones
        that the user's config allows. So this reads until the config is loaded and two answers agree.

        Args:
            wanted: A ``providerID/modelID`` that ends the read as soon as it is there.
            variant: The effort that ``wanted`` must have for that. The user's config can add efforts, so a model
                without it ends the read only when the config is loaded.

        Returns:
            The model entries.
        """
        before: list[str] | None = None
        while True:
            loaded = await self._has_loaded()
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                listed = await self._call("GET", "/api/model")
            entries = [entry for entry in listed["data"] if entry.get("enabled")]
            ids = [f"{entry['providerID']}/{entry['id']}" for entry in entries]
            found = wanted in ids and (not variant or loaded or variant in _variants(entries[ids.index(wanted)]))
            if found or (loaded and ids == before) or self._is_last_read():
                return entries
            before = ids if loaded else None
            await asyncio.sleep(_POLL_SECONDS)

    async def default_model(self) -> str | None:
        """Read the model that OpenCode uses when nobody picks one.

        Returns:
            The model as ``providerID/modelID``, or ``None`` when OpenCode names none.
        """
        entry = (await self._call("GET", "/api/model/default")).get("data")
        return f"{entry['providerID']}/{entry['id']}" if entry else None

    async def catalog_model(self, model: dict[str, str], variant: str = "") -> dict[str, Any] | None:
        """Read one model in the shape of the OpenCode 1 catalog.

        Args:
            model: The ``providerID`` and ``modelID``.
            variant: The effort that the user chose, or ``""``.

        Returns:
            The entry with its ``limit`` and ``variants``, or ``None``.
        """
        for entry in await self.models(f"{model['providerID']}/{model['modelID']}", variant):
            if (entry["providerID"], entry["id"]) == (model["providerID"], model["modelID"]):
                return {**entry, "variants": {name: {} for name in _variants(entry)}}
        return None

    async def add_mcp(self, name: str, config: dict[str, Any]) -> None:
        """Add an MCP server and wait until its connection attempt ends.

        Args:
            name: The server's name.
            config: The server's config.
        """
        # Without this, OpenCode 2 hides MCP tools behind its code tool.
        body = {"config": {**config, "codemode": False}}
        await self._call("PUT", f"/api/experimental/mcp/{name}", body)
        for _ in range(_POLL_TRIES):
            servers = (await self._call("GET", "/api/mcp"))["data"]
            status = next((server["status"]["status"] for server in servers if server["name"] == name), "")
            if status != "pending":
                return
            await asyncio.sleep(_POLL_SECONDS)

    async def create(self, cwd: str, rules: list[dict[str, str]]) -> str:
        """Create a session.

        Args:
            cwd: The chat's folder.
            rules: The OpenCode 1 permission rules.

        Returns:
            The session id.
        """
        body = {"location": {"directory": cwd}, "permissions": _permissions(rules)}
        self._session_id = str((await self._call("POST", "/api/session", body))["data"]["id"])
        return self._session_id

    async def resume(self, session_id: str, rules: list[dict[str, str]]) -> None:
        """Continue a session with this turn's permission rules.

        Args:
            session_id: The session.
            rules: The OpenCode 1 permission rules.
        """
        await self._call("PATCH", f"/api/session/{session_id}", {"permissions": _permissions(rules)})
        self._session_id = session_id

    async def fork(self, session_id: str, rollback_turns: int) -> str:
        """Copy a session, cut before the last ``rollback_turns`` user messages.

        Args:
            session_id: The session to copy.
            rollback_turns: How many user messages to leave out.

        Returns:
            The new session's id.

        Raises:
            ValueError: When the history holds fewer user messages.
        """
        body = {}
        if rollback_turns > 0:
            body["before"] = await self._boundary(session_id, rollback_turns)
        copy = str((await self._call("POST", f"/api/session/{session_id}/fork", body))["data"]["id"])
        if session_id in _BEFORE_PLAN:
            _BEFORE_PLAN[copy] = _BEFORE_PLAN[session_id]
        return copy

    async def title(self) -> str:
        """Read the session's title.

        Returns:
            The title; empty when the session has none.
        """
        return str((await self._call("GET", f"/api/session/{self._session_id}"))["data"].get("title") or "")

    async def _boundary(self, session_id: str, rollback_turns: int) -> str:
        """Find the message that a rewind cuts before.

        Args:
            session_id: The session.
            rollback_turns: How many user messages to leave out.

        Returns:
            The id of the first message to leave out: the user's, or the note that belongs to it.

        Raises:
            ValueError: When the history holds fewer user messages.
        """
        path = f"/api/session/{session_id}/message"
        query: dict[str, Any] = {"order": "desc", "limit": _PAGE_SIZE}
        users = 0
        boundary = ""
        while True:
            page = await self._call("GET", path, query=query)
            for message in page["data"]:
                if users == rollback_turns:
                    # A command's note goes with it, or a later turn would read the tags again.
                    if not (message.get("metadata") or {}).get(_NOTE_KEY):
                        return boundary
                    boundary = str(message["id"])
                elif message.get("type") == "user":
                    users += 1
                    boundary = str(message["id"])
            following = (page.get("cursor") or {}).get("next")
            if not following or not page["data"]:
                break
            query = {"cursor": following, "limit": _PAGE_SIZE}
        if users < rollback_turns:
            raise ValueError("The OpenCode fork or rewind boundary is no longer available.")
        return boundary

    async def configure(self, options: dict[str, Any]) -> None:
        """Set what OpenCode 1 takes with each prompt: the model, the agent and the system text.

        Args:
            options: The OpenCode 1 prompt options.
        """
        base = f"/api/session/{self._session_id}"
        model = {"id": options["model"]["modelID"], "providerID": options["model"]["providerID"]}
        if "variant" in options:
            model["variant"] = options["variant"]
        await self._call("POST", f"{base}/model", {"model": model})
        # The session keeps its agent, so a turn after a plan turn must go back to the agent before it.
        agent = options.get("agent")
        current = (await self._call("GET", base))["data"].get("agent")
        if agent == "plan" and current and current != "plan":
            _BEFORE_PLAN[self._session_id] = str(current)
        elif agent is None and current == "plan":
            agent = _BEFORE_PLAN.get(self._session_id, "build")
        if agent:
            await self._call("POST", f"{base}/agent", {"agent": agent})
        if "system" in options:
            path = f"/api/experimental/session/{self._session_id}/instructions/entries/skynet"
            await self._call("PUT", path, {"value": options["system"]})

    async def prompt(self, text: str, parts: list[dict[str, Any]], *, wait: bool = False) -> None:
        """Send a user message; a busy session takes it as a steer.

        Args:
            text: The message.
            parts: The OpenCode 1 prompt parts; only the files are read.
            wait: Wait with no time limit. The server answers a first prompt after the user's MCP servers
                connected or failed, and one that downloads its program takes longer than a normal request.
        """
        self._admitted_at = self._admitted_at or time.time() * 1000
        body = {"text": text, "files": _files(parts)}
        await self._call("POST", f"/api/session/{self._session_id}/prompt", body, wait=wait)

    async def steered(self) -> None:
        """Let the model read an accepted steer now, and not after the running command (T3 ``backgroundForSteers``)."""
        self._steered = True
        if self._movable:
            await self._move()

    async def _move(self) -> None:
        """Move the session's running command or script to the background."""
        # As in T3, a failed move only makes the steer wait. ``RuntimeError`` is an ``OpenCodeError``.
        with contextlib.suppress(RuntimeError):
            await self._call("POST", f"/api/session/{self._session_id}/background")

    async def note(self, text: str) -> None:
        """Add a text that the model reads before the next command.

        Args:
            text: The note.
        """
        # Without ``resume: False`` the note starts the agent, before the command arrives.
        body = {"text": text, "metadata": {_NOTE_KEY: True}, "resume": False}
        await self._call("POST", f"/api/session/{self._session_id}/synthetic", body)

    async def _has_mcp_ready(self) -> bool:
        """Tell whether no MCP server still connects, because each one adds its commands when it connects.

        Returns:
            Whether every server connected or failed.
        """
        try:
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                servers = (await self._call("GET", "/api/mcp"))["data"]
        except TimeoutError:
            return False
        except RuntimeError:
            # An ``OpenCodeError``: a server without this route.
            return True
        return all(server["status"]["status"] != "pending" for server in servers)

    async def commands(self) -> AsyncIterator[tuple[list[dict[str, Any]], bool, bool]]:
        """Read the slash commands again and again until the list is full.

        A new server repeats a short list for seconds while it loads its config and its MCP servers. So the list
        is full only when no MCP server still connects and the reads after that agree for a moment, or at a
        fixed age.

        Yields:
            The commands, whether the server loaded the user's config before this read, and whether the list is
            full. The last list is the only full one.
        """
        before: set[str] | None = None
        same_since = 0.0
        while True:
            last = self._is_last_read()
            loaded = last or await self._has_loaded()
            ready = last or (loaded and await self._has_mcp_ready())
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                listed = await self._call("GET", "/api/command")
            entries = [entry for entry in listed["data"] if isinstance(entry, dict)]
            names = {str(entry.get("name")) for entry in entries}
            now = time.monotonic()
            if not ready or names != before:
                before, same_since = names if ready else None, now
            full = last or (bool(names) and now - same_since >= _QUIET_SECONDS)
            yield entries, loaded, full
            if full:
                return
            await asyncio.sleep(_POLL_SECONDS)

    async def command(self, name: str, arguments: str, parts: list[dict[str, Any]]) -> None:
        """Run a slash command.

        Args:
            name: The command.
            arguments: The text after the name.
            parts: The OpenCode 1 prompt parts; only the files are read.
        """
        self._admitted_at = self._admitted_at or time.time() * 1000
        body = {"name": name, "text": arguments, "files": _files(parts)}
        await self._call("POST", f"/api/session/{self._session_id}/command", body)

    async def answer_permission(self, request_id: str, decision: str) -> None:
        """Answer a permission request.

        Args:
            request_id: The request.
            decision: ``once`` or ``reject``.
        """
        path = f"/api/session/{self._asked_by[request_id]}/permission/{request_id}/reply"
        await self._call("POST", path, {"decision": decision})

    async def answer_form(self, form_id: str, answers: list[list[str]], questions: list[dict[str, Any]]) -> None:
        """Answer the form of the question tool.

        Args:
            form_id: The form.
            answers: The answers, one list for each question.
            questions: The questions, as ``translate`` gave them.
        """
        answer = {
            question["key"]: values if question["multiple"] else values[0]
            for question, values in zip(questions, answers, strict=True)
            if values
        }
        await self._call("POST", f"/api/session/{self._asked_by[form_id]}/form/{form_id}/reply", {"answer": answer})

    async def interrupt(self) -> bool:
        """Stop the session's agent.

        Returns:
            Whether the agent was busy; an idle one reports no end.
        """
        return bool((await self._call("POST", f"/api/session/{self._session_id}/interrupt"))["interrupted"])

    def open_work(self) -> dict[str, str]:
        """Name the background work whose end did not come yet.

        Returns:
            The call that started each work, by the work's id.
        """
        return dict(self._open)

    def rest(self) -> None:
        """Mark the agent as idle after its turn, so a later event does not end the turn again."""
        self._ended = self._steered = False

    async def stop_job(self, work: str) -> None:
        """Stop one background command or subagent (T3 ``cancelScript``).

        Args:
            work: The id of its shell, session or job.
        """
        query = {"sessionID": self._session_id, "descendants": "true"}
        for job in (await self._call("GET", "/api/experimental/job", query=query))["data"]:
            if work in (job.get("shellID"), job.get("childSessionID"), job["id"]):
                await self._call("POST", f"/api/experimental/job/{job['id']}/cancel")

    async def stop_shells(self) -> None:
        """Stop the commands that still run, because the server ends with the turn."""
        for job in await self._jobs():
            if job["kind"] == "shell" and job["status"] == "running":
                await self._call("POST", f"/api/experimental/job/{job['id']}/cancel", query={"quiet": "true"})

    async def _jobs(self) -> list[dict[str, Any]]:
        """Read the background jobs that this turn started.

        Returns:
            The jobs of the session and of its subagents that OpenCode did not report to its model yet.
        """
        query = {"sessionID": self._session_id, "descendants": "true"}
        jobs = (await self._call("GET", "/api/experimental/job", query=query))["data"]
        return [job for job in jobs if job["time"]["started"] >= self._admitted_at]

    async def _wakes(self) -> bool:
        """Tell whether OpenCode will continue the reply by itself.

        A subagent always runs in the background in OpenCode 2, and OpenCode
        starts its model again with the result. This is the rule of OpenCode's
        own ``opencode run``: a persistent command never holds the reply. Work
        moves from job to inbox to active, so reading in this order misses none.

        Returns:
            Whether the reply is not complete yet.
        """
        jobs = await self._jobs()
        self._family |= {self._session_id, *(job["childSessionID"] for job in jobs if job.get("childSessionID"))}
        if any(not job.get("persistent") for job in jobs):
            return True
        for session_id in self._family:
            if (await self._call("GET", f"/api/session/{session_id}/inbox"))["data"]:
                return True
        return not self._family.isdisjoint((await self._call("GET", "/api/session/active"))["data"])

    async def translate(self, event: dict[str, Any]) -> list[dict[str, Any] | BackgroundEnded]:
        """Translate one event into OpenCode 1 events and ends of background work.

        Args:
            event: The OpenCode 2 event.

        Returns:
            The events, none for an event that the session does not use.
        """
        kind = str(event.get("type"))
        data = event.get("data") or {}
        session_id = data.get("sessionID")
        if kind == "session.created":
            return [_v1("session.created", info={"id": session_id, "parentID": data.get("parentID")})]
        if kind.startswith(("session.text.", "session.reasoning.")):
            return self._text(kind, data)
        if kind.startswith("session.tool."):
            before = set(self._movable)
            out = self._tool(kind.removeprefix("session.tool."), data)
            if self._steered and self._movable - before:
                await self._move()
            return out
        if kind == "session.inbox.delivered" and session_id == self._session_id:
            self._steered = False
            return []
        if kind == "session.step.ended":
            part = {"id": event.get("id"), "type": "step-finish", "tokens": data.get("tokens")}
            return [_v1("message.part.updated", part={**part, "sessionID": session_id})]
        if kind == "session.retry.scheduled":
            error = _error(data)
            status = {"type": "retry", "message": error["name"], "error": error}
            return [_v1("session.status", sessionID=session_id, status=status)]
        if kind == "session.compaction.ended":
            return [_v1("session.compacted", sessionID=session_id)]
        if kind == "permission.asked":
            self._asked_by[str(data.get("id"))] = str(session_id)
            request = {"permission": data.get("action"), "patterns": data.get("resources")}
            raw_id = str((data.get("source") or {}).get("id"))
            tool = {"callID": self._scoped.get((str(session_id), raw_id), raw_id)}
            return [{"type": kind, "properties": {**data, **request, "tool": tool}}]
        if kind == "form.created":
            return self._form(data.get("form") or {})
        if kind == "shell.exited":
            if isinstance(data.get("exit"), int):
                self._exits[str(data.get("id"))] = data["exit"]
            return []
        if kind == "experimental.job.updated":
            return [*self._job(data.get("info") or {}), *await self.settle()]
        if kind.startswith("session.execution."):
            return await self._execution(kind.removeprefix("session.execution."), data)
        return []

    async def _execution(self, state: str, data: dict[str, Any]) -> list[dict[str, Any] | BackgroundEnded]:
        """Translate the start or the end of a run of the agent.

        Args:
            state: ``started``, ``succeeded``, ``failed`` or ``interrupted``.
            data: The event's data.

        Returns:
            The turn's state change, if any.
        """
        if data.get("sessionID") != self._session_id:
            return [] if state == "started" else await self.settle()
        if state == "started":
            self._ended = False
            return [_v1("session.status", sessionID=self._session_id, status={"type": "busy"})]
        if state == "failed":
            return [_v1("session.error", sessionID=self._session_id, error=_error(data))]
        if state == "interrupted" and data.get("reason") != "superseded":
            return [_v1("session.error", sessionID=self._session_id, error={"name": "MessageAbortedError"})]
        self._ended = True
        return await self.settle()

    async def settle(self) -> list[dict[str, Any] | BackgroundEnded]:
        """End the turn when the agent is idle and nothing will wake it.

        Returns:
            The idle event, or none while the reply goes on.
        """
        if not self._ended or await self._wakes():
            return []
        return [_v1("session.idle", sessionID=self._session_id)]

    def _text(self, kind: str, data: dict[str, Any]) -> list[dict[str, Any] | BackgroundEnded]:
        """Translate a text or reasoning event.

        Args:
            kind: The event type.
            data: The event's data.

        Returns:
            The part events.
        """
        _, name, step = kind.split(".")
        part_id = f"{data.get('assistantMessageID')}:{name}:{data.get('ordinal')}"
        part = {"id": part_id, "sessionID": data.get("sessionID"), "type": name}
        if step == "delta":
            return [_v1("message.part.delta", partID=part_id, field="text", delta=data.get("delta"))]
        if step == "started":
            return [_v1("message.part.updated", part={**part, "text": ""})]
        if step != "ended":
            return []
        return [_v1("message.part.updated", part={**part, "text": data.get("text")})]

    def _tool(self, step: str, data: dict[str, Any]) -> list[dict[str, Any] | BackgroundEnded]:
        """Translate a tool event into a tool part.

        Args:
            step: The event type after ``session.tool.``.
            data: The event's data.

        Returns:
            The part event, and the end of background work that ended before this result.
        """
        call_id = raw_id = str(data.get("id"))
        if data.get("assistantMessageID"):
            call_id = f"{data['assistantMessageID']}:{raw_id}"
        self._scoped[str(data.get("sessionID")), raw_id] = call_id
        tool = self._tools.setdefault(call_id, {"name": "", "input": {}, "metadata": {}})
        if step == "input.started":
            tool["name"] = data.get("name")
            return []
        if step == "called":
            tool["input"] = data.get("input") or {}
        elif step not in ("progress", "success", "failed"):
            return []
        tool["metadata"] = {**tool["metadata"], **(data.get("metadata") or {})}
        if data.get("sessionID") == self._session_id:
            self._note_movable(step, call_id, tool)
        output = "\n".join(str(item["text"]) for item in data.get("content") or [] if item.get("type") == "text")
        state = {
            "status": {"success": "completed", "failed": "error"}.get(step, "running"),
            "input": tool["input"],
            "metadata": tool["metadata"],
            "title": tool["input"].get("description"),
            "output": output,
            "attachments": [item for item in data.get("content") or [] if item.get("type") == "file"],
            "error": (data.get("error") or {}).get("message"),
        }
        part = {"type": "tool", "sessionID": data.get("sessionID"), "callID": call_id, "tool": tool["name"]}
        out: list[dict[str, Any] | BackgroundEnded] = []
        # A script has no "running" status: only a moved one's result names its job.
        moved = tool["metadata"].get("jobID") if self._code_mode and tool["name"] == "execute" else None
        if step == "success" and (moved or tool["metadata"].get("status") == "running"):
            work = str(moved or tool["metadata"].get("shellID") or tool["metadata"].get("sessionID"))
            part["background"] = True
            self._open[work] = call_id
            if work in self._early:
                out = self._job(self._early.pop(work))
        if step == "success" and tool["name"] == "todowrite":
            todos = tool["metadata"].get("todos") or tool["input"].get("todos") or []
            out.append(_v1("todo.updated", sessionID=data.get("sessionID"), todos=todos))
        return [_v1("message.part.updated", part={**part, "state": state}), *out]

    def _note_movable(self, step: str, call_id: str, tool: dict[str, Any]) -> None:
        """Track whether OpenCode can move a call to the background.

        It ignores a move before the call's job exists, which the call's progress announces.

        Args:
            step: The event type after ``session.tool.``.
            call_id: The call.
            tool: The call's name, input and metadata.
        """
        movable = tool["metadata"].get("background") is True
        if tool["name"] in ("bash", "shell"):
            movable = tool["input"].get("background") is not True and bool(tool["metadata"].get("shellID"))
        elif tool["name"] != "execute":
            movable = False
        if step == "progress" and movable:
            self._movable.add(call_id)
        else:
            self._movable.discard(call_id)

    def _job(self, info: dict[str, Any]) -> list[dict[str, Any] | BackgroundEnded]:
        """Report the end of a background command or subagent.

        Args:
            info: The job.

        Returns:
            The end, or none while the job runs or when no call started it.
        """
        outcome = _JOB_OUTCOMES.get(str(info.get("status")))
        work = str(info.get("shellID") or info.get("childSessionID") or info.get("id"))
        if outcome is None:
            return []
        call_id = self._open.pop(work, None)
        if call_id is None:
            self._early[work] = info
            return []
        exit_code = self._exits.get(work)
        if outcome == "completed" and exit_code:
            outcome = "failed"
        return [BackgroundEnded(call_id, outcome, exit_code=exit_code)]

    def _form(self, form: dict[str, Any]) -> list[dict[str, Any] | BackgroundEnded]:
        """Translate the form of the question tool.

        Args:
            form: The form.

        Returns:
            The question request.
        """
        self._asked_by[str(form.get("id"))] = str(form.get("sessionID"))
        questions = [
            {
                "key": field.get("key"),
                "header": field.get("title"),
                "question": field.get("description"),
                "options": field.get("options") or [],
                "multiple": field.get("type") == "multiselect",
                "maxItems": field.get("maxItems"),
            }
            for field in form.get("fields") or []
        ]
        return [_v1("question.asked", id=form.get("id"), sessionID=form.get("sessionID"), questions=questions)]


def _v1(kind: str, **properties: Any) -> dict[str, Any]:
    """Build an OpenCode 1 event.

    Args:
        kind: The event type.
        **properties: The event's properties.

    Returns:
        The event.
    """
    return {"type": kind, "properties": properties}


def _error(data: dict[str, Any]) -> dict[str, Any]:
    """Read the error of a failed or retried request.

    Args:
        data: The event's data.

    Returns:
        The OpenCode 1 error, with the type, the HTTP status and the body of OpenCode 2.
    """
    error = data.get("error") or {}
    return {
        "name": error.get("message") or error.get("type"),
        "type": error.get("type"),
        "status": error.get("status"),
        "body": (error.get("response") or {}).get("body"),
    }


def _permissions(rules: list[dict[str, str]]) -> list[dict[str, str]]:
    """Translate the OpenCode 1 permission rules.

    Args:
        rules: The rules.

    Returns:
        The OpenCode 2 rules.
    """
    return [
        {
            "action": _ACTIONS.get(rule["permission"], rule["permission"]),
            "resource": rule["pattern"],
            "effect": rule["action"],
        }
        for rule in rules
    ]


def _files(parts: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Translate the file parts of a prompt.

    Args:
        parts: The OpenCode 1 prompt parts.

    Returns:
        The files.
    """
    return [{"uri": part["url"], "name": part["filename"]} for part in parts if part.get("type") == "file"]
