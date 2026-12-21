"""The Mac app's Terminal tab and the agent tools that type into it. [INTERNAL]

Each chat has one real login shell (:mod:`core.local.app_terminal`). The tab streams it
with ``GET /local/terminal/{chat}/output`` and sends keys and size changes. The agent uses
``terminal_run``, ``terminal_write``, ``terminal_read`` and ``terminal_stop``: they carry the
``agent`` tag, so the MCP mount projects them as tools, and they open the Terminal tab so the
user watches each key. ``terminal_run`` hands a step to the user: it types one command line
(a sign-in, a server) and the user finishes it in the tab.

Every route exists only in local mode. The agent routes are in the OpenAPI schema only in
local mode, so the hosted API contract does not change.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...config import settings
from ...local import app_terminal
from ...storage.artifacts import owns_chat
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import HostLoginInput, HostLoginSize, require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]
# Opens the Terminal tab beside the chat, the way ``open_tab`` does.
_TERMINAL_TAB = {"kind": "terminal", "ref": None, "preview": False}


# The body of ``POST /agent/terminal/write``.
class TerminalWriteRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat whose terminal gets the keys.")
    data: str = Field(
        min_length=1,
        max_length=8000,
        description=(
            "The keys to type. End a command with \\r to press Enter. \\u0003 is Ctrl+C, "
            "\\u0004 is Ctrl+D, \\u001b is Escape."
        ),
    )
    wait_seconds: float = Field(
        default=3.0, ge=0, le=60, description="How long to wait for the output to go quiet before the reply."
    )


# The body of ``POST /agent/terminal/read``.
class TerminalReadRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat whose terminal to read.")
    lines: int = Field(default=200, ge=1, le=1000, description="How many lines from the end of the screen to return.")
    wait_for_output_ms: int = Field(
        default=0,
        ge=0,
        le=30_000,
        description="Wait up to this long for new output first, for example while a command still runs.",
    )


# The body of ``POST /agent/terminal/run``.
class TerminalRunRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat whose terminal runs the command.")
    command: str = Field(
        min_length=1,
        max_length=4000,
        description="One complete shell command line, printable ASCII. Skynet presses Enter for you.",
    )
    wait_seconds: float = Field(
        default=5.0, ge=0, le=60, description="How long to wait for the command to end before the reply."
    )


# The body of ``POST /agent/terminal/stop``.
class TerminalStopRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat whose terminal to stop.")
    close: bool = Field(default=False, description="Also end the shell; the next run starts a new one.")


# The body of ``POST /local/terminal/{chat}/run``: a Run button on a chat code block.
class TerminalRunLine(BaseModel):
    command: str = Field(min_length=1, max_length=4000)


def _agent_reply(terminal: app_terminal.AppTerminal, lines: int | None = None, **extra: Any) -> dict[str, Any]:
    """Build the agent tool's reply, which also opens the Terminal tab.

    Args:
        terminal: The chat's shell.
        lines: How many screen lines to return; ``None`` returns the last 6000 characters.
        **extra: More fields for the ``terminal`` object, such as ``outcome``.

    Returns:
        ``{status: "queued", tab, terminal: {status, phase, last_exit, exit_code, screen, ...}}``.
    """
    return {
        "status": "queued",
        "tab": dict(_TERMINAL_TAB),
        "terminal": {
            "status": terminal.status,
            "phase": terminal.phase(),
            "last_exit": terminal.last_exit,
            "exit_code": terminal.exit_code,
            "screen": app_terminal.screen_text(terminal, lines),
            **extra,
        },
    }


async def _run_line(
    chat_id: str, command: str, opened_by: Literal["agent", "user"]
) -> tuple[app_terminal.AppTerminal | None, str, str | None]:
    """Check a command line, then type it into the chat's shell and press Enter.

    Args:
        chat_id: The chat.
        command: The command line.
        opened_by: Who asks; it starts the shell when none runs.

    Returns:
        The shell (``None`` when it did not start), the outcome, and the reason for a refused line.
    """
    reason = app_terminal.check_line(command)
    if reason is not None:
        return None, "invalid", reason
    reason = await app_terminal.parse_error(command)
    if reason is not None:
        return None, "syntax", reason
    try:
        terminal = app_terminal.ensure(chat_id, opened_by)
    except OSError:
        return None, "shell_not_started", None
    if opened_by == "user":
        terminal.user_typed = True
    return terminal, await app_terminal.run_line(terminal, command), None


def create_local_terminal_router(*, job_store: Any) -> APIRouter:
    """Build the Terminal tab routes and the agent's terminal tools.

    Args:
        job_store: Storage backend whose ``engine`` holds the chats.

    Returns:
        A router for ``/local/terminal/{chat}`` and ``/agent/terminal/{write,read}``.
    """
    router = APIRouter()

    def _owned(user: AuthenticatedUser, chat_id: str) -> None:
        """Refuse a chat the caller does not own.

        Args:
            user: The caller.
            chat_id: The chat.

        Raises:
            HTTPException: 404 for a chat that is not the caller's.
        """
        if not owns_chat(job_store.engine, user.username, chat_id):
            raise HTTPException(status_code=404, detail="No chat.")

    def _running(chat_id: str) -> app_terminal.AppTerminal:
        """Return the chat's running shell, starting one when needed.

        Args:
            chat_id: The chat.

        Returns:
            The shell.

        Raises:
            HTTPException: 503 when the shell cannot start.
        """
        try:
            return app_terminal.ensure(chat_id)
        except OSError as error:
            raise HTTPException(status_code=503, detail="The shell did not start.") from error

    def _existing(chat_id: str) -> app_terminal.AppTerminal:
        """Return the chat's shell.

        Args:
            chat_id: The chat.

        Returns:
            The shell, running or ended.

        Raises:
            HTTPException: 404 when the chat has no shell.
        """
        found = app_terminal.get(chat_id)
        if found is None:
            raise HTTPException(status_code=404, detail="No terminal.")
        return found

    @router.post("/local/terminal/{chat_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def open_terminal(chat_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start the chat's shell, or return the one that runs.

        Args:
            chat_id: The chat.
            user: The signed-in local user.

        Returns:
            ``{id, status, exit_code}``.
        """
        _owned(user, chat_id)
        return app_terminal.state(_running(chat_id))

    @router.get("/local/terminal/{chat_id}/output", include_in_schema=False, dependencies=_LOCAL_ONLY)
    async def terminal_output(
        chat_id: str,
        user: AuthenticatedUserDep,
        since: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Return the shell's output after an offset; waits up to 10 s for new output.

        Args:
            chat_id: The chat.
            user: The signed-in local user.
            since: The offset the view has.

        Returns:
            ``{id, status, exit_code, data, offset}``.
        """
        _owned(user, chat_id)
        terminal = _existing(chat_id)
        data, offset = await terminal.wait_output(since, 10.0)
        return {**app_terminal.state(terminal), "data": data, "offset": offset}

    @router.post("/local/terminal/{chat_id}/input", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def terminal_input(chat_id: str, body: HostLoginInput, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Send the user's keys to the shell.

        Args:
            chat_id: The chat.
            body: The keys.
            user: The signed-in local user.

        Returns:
            ``{id, status, exit_code}``.
        """
        _owned(user, chat_id)
        terminal = _existing(chat_id)
        terminal.user_input(body.data)
        return app_terminal.state(terminal)

    @router.post("/local/terminal/{chat_id}/run", include_in_schema=False, dependencies=_LOCAL_ONLY)
    async def terminal_run_line(chat_id: str, body: TerminalRunLine, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Run a chat code block's command line in the chat's shell, for the Run button.

        Args:
            chat_id: The chat.
            body: The command line.
            user: The signed-in local user.

        Returns:
            ``{id, status, exit_code, outcome, detail}``; ``id`` is ``null`` when no shell started.
        """
        _owned(user, chat_id)
        terminal, outcome, detail = await _run_line(chat_id, body.command, "user")
        base = app_terminal.state(terminal) if terminal else {"id": None, "status": "failed", "exit_code": None}
        return {**base, "outcome": outcome, "detail": detail}

    @router.post("/local/terminal/{chat_id}/resize", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def terminal_resize(chat_id: str, body: HostLoginSize, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Give the shell the view's new size.

        Args:
            chat_id: The chat.
            body: The width and height in cells.
            user: The signed-in local user.

        Returns:
            ``{id, status, exit_code}``.
        """
        _owned(user, chat_id)
        terminal = _existing(chat_id)
        terminal.resize(body.cols, body.rows)
        return app_terminal.state(terminal)

    @router.delete("/local/terminal/{chat_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def close_terminal(chat_id: str, user: AuthenticatedUserDep) -> dict[str, bool]:
        """Stop the chat's shell.

        Args:
            chat_id: The chat.
            user: The signed-in local user.

        Returns:
            ``{closed: true}``.
        """
        _owned(user, chat_id)
        app_terminal.close(chat_id)
        return {"closed": True}

    @router.post(
        "/agent/terminal/write",
        operation_id="terminal_write",
        summary="Type into the user's terminal",
        tags=["agent"],
        include_in_schema=settings.local_mode,
        dependencies=_LOCAL_ONLY,
    )
    async def terminal_write(req: TerminalWriteRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Type keys into the chat's real shell on this Mac; the user watches it in the Terminal tab.

        The shell is the user's login shell in their home folder. It keeps its state between
        calls (folder, variables, running programs), and the user can type in it too. Send
        Ctrl+C (\\u0003) to stop a command that hangs in a shell you opened.

        Args:
            req: The chat, the keys and how long to wait for output.
            user: The caller.

        Returns:
            ``{status: "queued", tab, terminal: {status, phase, last_exit, exit_code, screen}}``:
            ``screen`` is the end of the output as plain text. ``{status: "error", code}`` for an
            unknown chat, a shell that did not start, ``in_use`` while the user types a line, or
            ``not_yours`` for Ctrl+C, Ctrl+D, Ctrl+Z, Ctrl+\\ or Ctrl+Y in a shell the user opened or typed in.
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        try:
            terminal = app_terminal.ensure(req.conversation_id, "agent")
        except OSError:
            return {"status": "error", "code": "shell_not_started"}
        if terminal.typed_since_prompt:
            return {"status": "error", "code": "in_use"}
        # Ctrl+C, Ctrl+D, Ctrl+Z, Ctrl+\\ and Ctrl+Y stop or end the user's own work.
        if any(key in req.data for key in "\x03\x04\x1a\x1c\x19") and (
            terminal.opened_by != "agent" or terminal.user_typed
        ):
            return {"status": "error", "code": "not_yours"}
        terminal.write(req.data)
        await app_terminal.settle(terminal, req.wait_seconds)
        return _agent_reply(terminal)

    @router.post(
        "/agent/terminal/read",
        operation_id="terminal_read",
        summary="Read the user's terminal",
        tags=["agent"],
        include_in_schema=settings.local_mode,
        dependencies=_LOCAL_ONLY,
    )
    async def terminal_read(req: TerminalReadRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Read the end of the chat's terminal, for example after a long command or what the user typed.

        ``phase`` tells whether the shell waits at a prompt (``idle``) or a command still runs.

        Args:
            req: The chat, how many lines, and how long to wait for new output.
            user: The caller.

        Returns:
            The same reply as ``terminal_write``; ``{status: "error", code: "no_terminal"}``
            when the chat has no terminal yet.
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        terminal = app_terminal.get(req.conversation_id)
        if terminal is None:
            return {"status": "error", "code": "no_terminal"}
        await app_terminal.wait_for_output(terminal, req.wait_for_output_ms / 1000)
        return _agent_reply(terminal, req.lines)

    @router.post(
        "/agent/terminal/run",
        operation_id="terminal_run",
        summary="Run a command in the user's terminal",
        tags=["agent"],
        include_in_schema=settings.local_mode,
        dependencies=_LOCAL_ONLY,
    )
    async def terminal_run(req: TerminalRunRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Type one command line into the chat's real shell on this Mac and press Enter.

        The Terminal tab opens beside the chat, so the user sees the command run and can take
        over: a browser sign-in, a password prompt, a long-running server. Use it in place of
        asking the user to run a command themselves. Skynet types the line only when the shell
        waits at a prompt and the user has no half-typed line, and it checks the syntax first.

        Args:
            req: The chat, the command line and how long to wait for it to end.
            user: The caller.

        Returns:
            The ``terminal_read`` reply plus ``terminal.outcome``: ``typed`` (it started; ``phase``
            says whether it still runs), ``unfinished`` (the shell wanted more input, so Skynet
            pressed Ctrl+C), ``busy`` (a command already runs), ``in_use`` (the user is typing),
            ``not_ready`` (no prompt yet) or ``shell_gone``. ``{status: "error", code}`` for an
            unknown chat, a shell that did not start, or a refused line (``invalid``, ``syntax``,
            with ``detail``).
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        terminal, outcome, detail = await _run_line(req.conversation_id, req.command, "agent")
        if terminal is None:
            return {"status": "error", "code": outcome, **({"detail": detail} if detail else {})}
        if outcome == "typed":
            await app_terminal.wait_for_end(terminal, req.wait_seconds)
        return _agent_reply(terminal, outcome=outcome)

    @router.post(
        "/agent/terminal/stop",
        operation_id="terminal_stop",
        summary="Stop the command in the user's terminal",
        tags=["agent"],
        include_in_schema=settings.local_mode,
        dependencies=_LOCAL_ONLY,
    )
    async def terminal_stop(req: TerminalStopRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Press Ctrl+C in a terminal you opened, for example to stop a server you started.

        It works only on a shell your tools started and the user never typed in; the user's own
        work is theirs to stop. ``close`` also ends the shell.

        Args:
            req: The chat, and whether to end the shell.
            user: The caller.

        Returns:
            The ``terminal_read`` reply with the last 20 lines; ``phase`` is ``idle`` when the
            command stopped, ``running`` when it ignored Ctrl+C, ``exited`` after ``close``.
            ``{status: "error", code}``: ``no_terminal``, or ``not_yours`` for a shell the user
            opened or typed in.
        """
        if not owns_chat(job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        terminal = app_terminal.get(req.conversation_id)
        if terminal is None:
            return {"status": "error", "code": "no_terminal"}
        if terminal.opened_by != "agent" or terminal.user_typed:
            return {"status": "error", "code": "not_yours"}
        if req.close:
            # ``end`` waits for the shell to stop, so it runs off the event loop.
            await asyncio.to_thread(app_terminal.end, req.conversation_id)
            await app_terminal.settle(terminal, 2.0)
        else:
            await app_terminal.stop(terminal)
        return _agent_reply(terminal, 20)

    return router
