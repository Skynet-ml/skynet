"""The Mac app's Terminal tab and the agent tools that type into it. [INTERNAL]

Each chat has one real login shell (:mod:`core.local.app_terminal`). The tab streams it
with ``GET /local/terminal/{chat}/output`` and sends keys and size changes. The user can
open more shells in the tab; the ``tab`` query picks one, and the agent uses tab 0. The agent uses
``terminal_run``, ``terminal_write``, ``terminal_read`` and ``terminal_stop``: they carry the
``agent`` tag, so the MCP mount projects them as tools. The Terminal tab does not open by itself;
the user opens it to watch. In a chat of the local engine the tab and the tools have the engine's own shell
(:mod:`core.local.t3.terminal`). ``terminal_run`` hands a step to the user: it types one command line
(a sign-in, a server) and the user finishes it in the tab.

Every route exists only in local mode. The agent routes are in the OpenAPI schema only in
local mode, so the hosted API contract does not change.
"""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import settings
from ...local import app_terminal, chat_worktrees, wsl_engine
from ...local.cli_accounts import AccountError
from ...local.picked_folders import is_picked
from ...local.t3.terminal import EngineOffError, EngineTerminal, is_engine_chat
from ...local.t3.worktree_folder import open_worktree
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...storage.artifacts import owns_chat
from ...storage.models import AgentConversationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import HostLoginInput, HostLoginSize, require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]
# Which of the chat's shells a ``/local/terminal`` route uses; 0 is the agent's.
TabQuery = Annotated[int, Query(ge=0, le=99)]
# The key prefix of a new chat's Terminal tab, before the chat has an id.
DRAFT_PREFIX = "draft-"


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


# The body of ``POST /local/terminal/{chat}``: the CLI accounts the user picked and did not send yet.
class TerminalAccounts(BaseModel):
    accounts: dict[str, str] = Field(default_factory=dict)


# The body of ``POST /local/terminal/{chat}/run``: a Run button on a chat code block.
class TerminalRunLine(TerminalAccounts):
    command: str = Field(min_length=1, max_length=4000)
    stop_on_settle: bool = False


def _agent_reply(terminal: app_terminal.AppTerminal, lines: int | None = None, **extra: Any) -> dict[str, Any]:
    """Build the agent tool's reply. It opens no tab: only the user opens the Terminal tab.

    Args:
        terminal: The chat's shell.
        lines: How many screen lines to return; ``None`` returns the last 6000 characters.
        **extra: More fields for the ``terminal`` object, such as ``outcome``.

    Returns:
        ``{status: "queued", terminal: {status, phase, last_exit, exit_code, screen, ...}}``.
    """
    return {
        "status": "queued",
        "terminal": {
            "status": terminal.status,
            "phase": terminal.phase(),
            "last_exit": terminal.last_exit,
            "exit_code": terminal.exit_code,
            "screen": app_terminal.screen_text(terminal, lines),
            **extra,
        },
    }


def _draft_owner(user: AuthenticatedUser, chat_id: str) -> str | None:
    """Name the owner a new shell records: a draft has no saved chat that names one.

    Args:
        user: The caller.
        chat_id: The chat, or its draft key.

    Returns:
        The caller for a draft, ``None`` for a saved chat.
    """
    return user.username if chat_id.startswith(DRAFT_PREFIX) else None


def _chat_folder(key: str) -> Path | None:
    """Return the folder that keeps the CLI accounts of a shell's chat.

    Args:
        key: The shell's key (:func:`app_terminal.key`).

    Returns:
        The folder, or ``None`` for a draft, which has no chat yet.
    """
    return None if key.startswith(DRAFT_PREFIX) else local_workspace(key.split("#", 1)[0])


async def _shell(
    key: str,
    opened_by: Literal["agent", "user"],
    draft_owner: str | None = None,
    accounts: dict[str, str] | None = None,
    cwd: Path | None = None,
    stop_on_settle: bool = False,
) -> app_terminal.AppTerminal:
    """Return the running shell of a chat, and start one when there is none.

    Args:
        key: The shell's key (:func:`app_terminal.key`).
        opened_by: Who starts the shell, when a new one starts.
        draft_owner: The caller, when the chat is a draft.
        accounts: The CLI accounts that the user picked, by provider id. The engine's shell does not use them.
        cwd: The folder that a new shell of Skynet starts in.
        stop_on_settle: Let the engine close a new shell of its own when the chat becomes done.

    Returns:
        The shell: the engine's own one for a chat of the engine.

    Raises:
        EngineOffError: The chat is the engine's, and the engine does not run.
        OSError: The shell did not start.
        AccountError: A CLI account of the chat cannot be used.
    """
    engine = argv = None
    if key.startswith(DRAFT_PREFIX):
        # The engine has no shell without a chat, and the new chat's folder and CLIs are in the Linux system.
        argv = wsl_engine.shell_command() if wsl_engine.is_on() else None
    elif await is_engine_chat(key.split("#", 1)[0]):
        engine = partial(EngineTerminal, key, asyncio.get_running_loop(), stop_on_settle=stop_on_settle)
    terminal = await asyncio.to_thread(
        app_terminal.ensure,
        key,
        opened_by,
        draft_owner,
        chat_folder=_chat_folder(key),
        accounts=accounts,
        cwd=cwd,
        engine=engine,
        argv=argv,
    )
    if isinstance(terminal, EngineTerminal):
        await terminal.opened()
    return terminal


async def _run_line(
    chat_id: str,
    command: str,
    opened_by: Literal["agent", "user"],
    draft_owner: str | None = None,
    accounts: dict[str, str] | None = None,
    cwd: Path | None = None,
    stop_on_settle: bool = False,
) -> tuple[app_terminal.AppTerminal | None, str, str | None]:
    """Check a command line, then type it into the chat's shell and press Enter.

    Args:
        chat_id: The shell's key: the chat, or one Terminal tab of it.
        command: The command line.
        opened_by: Who asks; it starts the shell when none runs.
        draft_owner: The caller, when the chat is a draft.
        accounts: The CLI accounts that the user picked, by provider id.
        cwd: The folder that a new shell starts in.
        stop_on_settle: Let the engine close a new shell of its own when the chat becomes done.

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
        terminal = await _shell(chat_id, opened_by, draft_owner, accounts, cwd, stop_on_settle)
    except EngineOffError:
        return None, "engine_off", None
    except (OSError, AccountError):
        return None, "shell_not_started", None
    if opened_by == "user":
        terminal.user_typed = True
    return terminal, await app_terminal.run_line(terminal, command), None


def create_local_terminal_router(*, job_store: Any) -> APIRouter:
    """Build the Terminal tab routes and the agent's terminal tools.

    Args:
        job_store: Storage backend whose ``engine`` holds the chats.

    Returns:
        A router for ``/local/terminal/{chat}`` and ``/agent/terminal/{write,read,run,stop}``.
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
        # A new chat has no id until its first message, so its Terminal tab uses a draft key.
        if chat_id.startswith(DRAFT_PREFIX):
            if not app_terminal.use_draft(chat_id, user.username):
                raise HTTPException(status_code=404, detail="No chat.")
            return
        if not owns_chat(job_store.engine, user.username, chat_id):
            raise HTTPException(status_code=404, detail="No chat.")

    def _saved_folder(chat_id: str) -> str | None:
        """Read the folder of a chat from Skynet's own rows.

        Args:
            chat_id: The chat.

        Returns:
            The chat's worktree or project folder, if it has one.
        """
        with Session(job_store.engine) as session:
            chat = session.get(AgentConversationModel, chat_id)
            return chat_worktrees.work_folder(session, chat) if chat is not None else None

    def _usable(folder: str) -> Path | None:
        """Check a chat's folder before a shell starts in it.

        Args:
            folder: The folder.

        Returns:
            The folder, or ``None`` when it is gone or not picked.
        """
        path = Path(folder)
        return path if is_picked(path, settings.local_state_dir) and path.is_dir() else None

    async def _work_folder(chat_id: str) -> Path | None:
        """Give the folder that a new shell starts in. The caller checked that the user owns the chat.

        Args:
            chat_id: The shell's key (:func:`app_terminal.key`).

        Returns:
            The chat's worktree or project folder; ``None`` for a draft, or a folder that is gone or not picked.
        """
        if chat_id.startswith(DRAFT_PREFIX):
            return None
        saved_id = chat_id.split("#", 1)[0]
        folder = await open_worktree(saved_id) or await asyncio.to_thread(_saved_folder, saved_id)
        return await asyncio.to_thread(_usable, folder) if folder else None

    def _existing(chat_id: str) -> app_terminal.AppTerminal:
        """Return the chat's shell.

        Args:
            chat_id: The shell's key (:func:`app_terminal.key`).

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
    async def open_terminal(
        chat_id: str, user: AuthenticatedUserDep, tab: TabQuery = 0, body: TerminalAccounts | None = None
    ) -> dict[str, Any]:
        """Start the chat's shell, or return the one that runs.

        Args:
            chat_id: The chat.
            user: The signed-in local user.
            tab: The Terminal tab.
            body: The CLI accounts that a new shell uses; without it, the chat's own.

        Returns:
            ``{id, status, exit_code}``.

        Raises:
            HTTPException: 503 when the shell cannot start, 409 with the reason for an account that cannot be used.
        """
        await asyncio.to_thread(_owned, user, chat_id)
        accounts = body.accounts if body else {}
        key = app_terminal.key(chat_id, tab)
        try:
            terminal = await _shell(key, "user", _draft_owner(user, chat_id), accounts, await _work_folder(key))
        except AccountError as error:
            raise HTTPException(status_code=409, detail=error.reason) from error
        except EngineOffError as error:
            raise HTTPException(status_code=503, detail="The chat engine does not run.") from error
        except OSError as error:
            raise HTTPException(status_code=503, detail="The shell did not start.") from error
        return app_terminal.state(terminal)

    @router.get("/local/terminal/{chat_id}/output", include_in_schema=False, dependencies=_LOCAL_ONLY)
    async def terminal_output(
        chat_id: str,
        user: AuthenticatedUserDep,
        since: Annotated[int, Query(ge=0)] = 0,
        tab: TabQuery = 0,
    ) -> dict[str, Any]:
        """Return the shell's output after an offset; waits up to 10 s for new output.

        Args:
            chat_id: The chat.
            user: The signed-in local user.
            since: The offset the view has.
            tab: The Terminal tab.

        Returns:
            ``{id, status, exit_code, data, offset}``.
        """
        await asyncio.to_thread(_owned, user, chat_id)
        terminal = _existing(app_terminal.key(chat_id, tab))
        data, offset = await terminal.wait_output(since, 10.0)
        return {**app_terminal.state(terminal), "data": data, "offset": offset}

    @router.get("/local/terminal/{chat_id}/activity", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def terminal_activity(chat_id: str, user: AuthenticatedUserDep, tab: TabQuery = 0) -> dict[str, Any]:
        """Tell whether a program runs in one tab's shell, for the question before the tab closes.

        Args:
            chat_id: The chat.
            user: The signed-in local user.
            tab: The Terminal tab.

        Returns:
            ``{running, command}``; ``command`` is ``null`` when the program's name is not known.
        """
        _owned(user, chat_id)
        terminal = app_terminal.get(app_terminal.key(chat_id, tab))
        running, command = terminal.running_program() if terminal else (False, None)
        return {"running": running, "command": command}

    @router.post("/local/terminal/{chat_id}/input", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def terminal_input(
        chat_id: str, body: HostLoginInput, user: AuthenticatedUserDep, tab: TabQuery = 0
    ) -> dict[str, Any]:
        """Send the user's keys to the shell.

        Args:
            chat_id: The chat.
            body: The keys.
            user: The signed-in local user.
            tab: The Terminal tab.

        Returns:
            ``{id, status, exit_code}``.
        """
        _owned(user, chat_id)
        terminal = _existing(app_terminal.key(chat_id, tab))
        terminal.user_input(body.data)
        return app_terminal.state(terminal)

    @router.post("/local/terminal/{chat_id}/run", include_in_schema=False, dependencies=_LOCAL_ONLY)
    async def terminal_run_line(
        chat_id: str, body: TerminalRunLine, user: AuthenticatedUserDep, tab: TabQuery = 0
    ) -> dict[str, Any]:
        """Run a command line in a shell of the chat, for a code block's Run button and for a project action.

        Args:
            chat_id: The chat.
            body: The command line.
            user: The signed-in local user.
            tab: The Terminal tab.

        Returns:
            ``{id, status, exit_code, outcome, detail}``; ``id`` is ``null`` when no shell started.
        """
        await asyncio.to_thread(_owned, user, chat_id)
        key = app_terminal.key(chat_id, tab)
        terminal, outcome, detail = await _run_line(
            key,
            body.command,
            "user",
            _draft_owner(user, chat_id),
            body.accounts,
            await _work_folder(key),
            body.stop_on_settle,
        )
        base = app_terminal.state(terminal) if terminal else {"id": None, "status": "failed", "exit_code": None}
        return {**base, "outcome": outcome, "detail": detail}

    @router.post("/local/terminal/{chat_id}/resize", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def terminal_resize(
        chat_id: str, body: HostLoginSize, user: AuthenticatedUserDep, tab: TabQuery = 0
    ) -> dict[str, Any]:
        """Give the shell the view's new size.

        Args:
            chat_id: The chat.
            body: The width and height in cells.
            user: The signed-in local user.
            tab: The Terminal tab.

        Returns:
            ``{id, status, exit_code}``.
        """
        _owned(user, chat_id)
        terminal = _existing(app_terminal.key(chat_id, tab))
        terminal.resize(body.cols, body.rows)
        return app_terminal.state(terminal)

    @router.post("/local/terminal/{chat_id}/clear", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def terminal_clear(chat_id: str, user: AuthenticatedUserDep, tab: TabQuery = 0) -> dict[str, Any]:
        """Drop the output that the app keeps, so a new view of the shell starts empty.

        Args:
            chat_id: The chat.
            user: The signed-in local user.
            tab: The Terminal tab.

        Returns:
            ``{id, status, exit_code}``.
        """
        _owned(user, chat_id)
        terminal = _existing(app_terminal.key(chat_id, tab))
        terminal.clear()
        return app_terminal.state(terminal)

    @router.post("/local/terminal/{draft}/adopt", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def adopt_terminal(
        draft: str, user: AuthenticatedUserDep, chat: Annotated[str, Query(min_length=1)]
    ) -> dict[str, dict[int, int]]:
        """Give a new chat's draft shells to the chat that its first message saved.

        Args:
            draft: The draft key.
            chat: The saved chat.
            user: The signed-in local user.

        Returns:
            ``{moved: {old tab: new tab}}`` for each shell whose tab number the chat used already.

        Raises:
            HTTPException: 404 for a key that is not a draft, or a chat that is not the caller's.
        """
        if not draft.startswith(DRAFT_PREFIX) or chat.startswith(DRAFT_PREFIX):
            raise HTTPException(status_code=404, detail="No draft.")
        _owned(user, draft)
        _owned(user, chat)
        return {"moved": app_terminal.adopt(draft, chat)}

    @router.delete("/local/terminal/{chat_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def close_terminal(chat_id: str, user: AuthenticatedUserDep, tab: TabQuery = 0) -> dict[str, bool]:
        """Stop one tab's shell.

        Args:
            chat_id: The chat.
            user: The signed-in local user.
            tab: The Terminal tab.

        Returns:
            ``{closed: true}``.
        """
        _owned(user, chat_id)
        app_terminal.close_tab(chat_id, tab)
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
        """Type keys into the chat's real shell on this computer; the user can watch it in the Terminal tab.

        The shell is the user's own shell, in the chat's folder when it has one. It keeps its state between
        calls (folder, variables, running programs), and the user can type in it too. Send
        Ctrl+C (\\u0003) to stop a command that hangs in a shell you opened.

        Args:
            req: The chat, the keys and how long to wait for output.
            user: The caller.

        Returns:
            ``{status: "queued", terminal: {status, phase, last_exit, exit_code, screen}}``:
            ``screen`` is the end of the output as plain text. ``{status: "error", code}`` for an
            unknown chat, a shell that did not start, ``engine_off`` when the chat's engine does not run,
            ``in_use`` while the user types a line, or ``not_yours`` for Ctrl+C, Ctrl+D, Ctrl+Z, Ctrl+\\ or
            Ctrl+Y in a shell the user opened or typed in.
        """
        if not await asyncio.to_thread(owns_chat, job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        try:
            terminal = await _shell(req.conversation_id, "agent", cwd=await _work_folder(req.conversation_id))
        except EngineOffError:
            return {"status": "error", "code": "engine_off"}
        except (OSError, AccountError):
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
            when the chat has no terminal yet, ``engine_off`` when the chat's engine does not run.
        """
        if not await asyncio.to_thread(owns_chat, job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        terminal = app_terminal.get(req.conversation_id)
        if terminal is None:
            return {"status": "error", "code": "no_terminal"}
        if terminal.lost:
            try:
                terminal = await _shell(req.conversation_id, "agent")
            except EngineOffError:
                return {"status": "error", "code": "engine_off"}
            except OSError:
                return {"status": "error", "code": "shell_not_started"}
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
        """Type one command line into the chat's real shell on this computer and press Enter.

        The Terminal tab does not open by itself. The user opens it beside the chat to see the
        command run and to take over: a browser sign-in, a password prompt, a long-running server. Use it in place of
        asking the user to run a command themselves, or when the user asks for the terminal.
        Do not use it for your own work (a script, a download, a search, git, tests): run that
        with your own command tool. Skynet types the line only when the shell
        waits at a prompt and the user has no half-typed line, and it checks the syntax first.

        Args:
            req: The chat, the command line and how long to wait for it to end.
            user: The caller.

        Returns:
            The ``terminal_read`` reply plus ``terminal.outcome``: ``typed`` (it started; ``phase``
            says whether it still runs), ``unfinished`` (the shell wanted more input, so Skynet
            pressed Ctrl+C), ``busy`` (a command already runs), ``in_use`` (the user is typing),
            ``not_ready`` (no prompt yet) or ``shell_gone``. ``{status: "error", code}`` for an
            unknown chat, a shell that did not start, ``engine_off`` when the chat's engine does not
            run, or a refused line (``invalid``, ``syntax``, with ``detail``).
        """
        if not await asyncio.to_thread(owns_chat, job_store.engine, user.username, req.conversation_id):
            return {"status": "error", "code": "chat_not_found"}
        terminal, outcome, detail = await _run_line(
            req.conversation_id,
            req.command,
            "agent",
            cwd=await _work_folder(req.conversation_id),
        )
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
        if not await asyncio.to_thread(owns_chat, job_store.engine, user.username, req.conversation_id):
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
