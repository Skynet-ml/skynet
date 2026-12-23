"""What a chat, its reload and its forks say about background work, for each way that the work can end.

One rule holds in the whole table: a row names a cause only when the end that
was stored for it gives that cause, or when the crash record proves that the
app closed.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.routers import agent_history, generalist_agent
from core.api.routers.chat_share import create_chat_share_router
from core.api.tests.test_agent_history_router import _ALICE, _client, _MemStore, _seed
from core.api.tests.turn_ends import crash_app
from core.config import settings
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import BackgroundEnded
from core.service_gateway.agents import command_groups, host_shell
from core.service_gateway.agents.local_command_runner import SessionTable
from core.storage.models import AgentMessageModel

_End = tuple[str | None, str | None]
_OPEN: _End = (None, None)
_UNKNOWN: _End = ("lost", "cli_closed")
_IN_SOURCE: _End = ("lost", "stays_in_source")
# Each cause and the end that the chat hears. A crash tells nobody but leaves its record, and an old row has no
# record at all.
_CAUSES: dict[str, _End] = {
    "completed": ("completed", None),
    "failed": ("failed", None),
    "stopped": ("cancelled", None),
    "time limit": ("lost", "time_limit"),
    "too many": ("lost", "too_many"),
    "sign-out": ("lost", "signed_out"),
    "quit": ("lost", "app_closed"),
    "crash": _OPEN,
    "no record": _OPEN,
}
_VIEWS = ("live", "reload", "reload during the exit", "fork before the end", "fork after the end")


class _Cli(kept_clis.KeptCli):
    """A kept CLI whose exit waits for the test."""

    exits: asyncio.Event

    async def shut(self) -> None:
        """Wait for the test, then end the process."""
        await self.exits.wait()
        if self.proc.returncode is None:
            self.proc.kill()
        await self.proc.wait()


def _expected(cause: str, view: str) -> _End:
    """Give the one true answer for a cell of the table.

    Args:
        cause: How the work ends.
        view: Who looks at it.

    Returns:
        The end and its reason.
    """
    told = _CAUSES[cause]
    if view == "live":
        return told
    if view == "fork before the end" and cause != "no record":
        return _IN_SOURCE
    if cause == "crash":
        return _CAUSES["quit"]
    if view == "reload during the exit" and told[0] == "lost":
        return _OPEN
    return told if told[0] else _UNKNOWN


def _read(client: TestClient, chat: str = "c-1") -> _End:
    """Read the row as a reload shows it. The test's loop waits, so nothing ends or is saved meanwhile.

    Args:
        client: The chat's reader.
        chat: The chat.

    Returns:
        The end and its reason.
    """
    [call] = client.get(f"/agent/conversations/{chat}").json()["messages"][0]["tool_calls"]
    return call["payload"].get("backgroundEnd"), call["payload"].get("backgroundReason")


def _fork(client: TestClient) -> str:
    """Fork the chat with its one reply.

    Args:
        client: The chat's owner.

    Returns:
        The fork's id.
    """
    reply = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def _store_call(store: _MemStore, call: dict[str, Any]) -> None:
    """Store a chat whose one reply has one tool call.

    Args:
        store: The chat database.
        call: The call.
    """
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add(AgentMessageModel(conversation_id="c-1", role="assistant", content="ok", tool_calls=[call]))
        session.commit()


@asynccontextmanager
async def _kept_work(ends: generalist_agent._TurnEnds) -> AsyncGenerator[_Cli]:
    """Keep a CLI up with one open call, and leave nothing behind.

    Args:
        ends: Hears of the work's end.

    Yields:
        The CLI.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)", start_new_session=True
    )
    entry = _Cli(
        provider_id="fake",
        proc=proc,
        loop=asyncio.get_running_loop(),
        takes_turns=False,
        open_tasks={"t"},
        task_calls={"t": "w"},
        on_background_end=ends.record,
    )
    entry.exits = asyncio.Event()
    kept_clis.park("s", entry)
    try:
        yield entry
    finally:
        entry.exits.set()
        await _settle()
        kept_clis.kept.pop("s", None)
        kept_clis.sign_outs.clear()
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def _settle() -> None:
    """Wait until every CLI exited and every end is stored."""
    while kept_clis.closing or generalist_agent._END_SAVES or kept_clis._ending:
        await asyncio.gather(asyncio.sleep(0.01), *kept_clis.closing, *generalist_agent._END_SAVES)


async def _end_work(cause: str, entry: _Cli) -> None:
    """End the work of a kept CLI.

    Args:
        cause: How it ends.
        entry: The CLI.
    """
    outcome = _CAUSES[cause][0]
    if cause in ("completed", "failed", "stopped"):
        assert outcome is not None
        assert entry.on_background_end is not None
        entry.on_background_end([BackgroundEnded("w", cast(Any, outcome))])
        await asyncio.gather(*generalist_agent._END_SAVES)
        entry.open_tasks.clear()
        kept_clis.lose("s", entry, kept_clis.LOST_TIME_LIMIT)
    elif cause == "sign-out":
        await kept_clis.stop_provider("fake")
    elif cause == "quit":
        kept_clis.quit_all()
    elif cause == "crash":
        kept_clis.kill_all()
        # Off the loop, which must see the exit of the killed CLI.
        await asyncio.to_thread(crash_app, entry.proc.pid)
    else:
        kept_clis.lose("s", entry, {"time limit": "time_limit", "too many": "too_many"}[cause])


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[TestClient, _MemStore]:
    """Give an empty chat database of the Mac app.

    Args:
        monkeypatch: Sets the app's mode.
        tmp_path: The app's state folder.

    Returns:
        Its owner's client and the database.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(command_groups, "_own_folder", None)
    return _client(_ALICE)


@pytest.mark.parametrize("view", _VIEWS)
@pytest.mark.parametrize("cause", _CAUSES)
async def test_a_row_names_a_cause_only_when_its_end_was_stored(
    chat: tuple[TestClient, _MemStore], cause: str, view: str
) -> None:
    """Every way to look at ended work gives the stored or proven end, or says only that the CLI is gone.

    Args:
        chat: The chat's owner and database.
        cause: How the work ends.
        view: Who looks at it.
    """
    client, store = chat
    _store_call(store, {"id": "w", "tool": "Bash", "status": "done", "payload": {"background": True}})
    ends = generalist_agent._TurnEnds(store.engine, "c-1")
    if view != "live":
        ends.release()
    async with _kept_work(ends) as entry:
        if cause == "no record":
            kept_clis.kill_all()
        fork = _fork(client) if view == "fork before the end" else None
        if cause != "no record":
            assert _read(client) == _OPEN
            await _end_work(cause, entry)
        if view == "reload during the exit":
            assert _read(client) == _expected(cause, view)
        entry.exits.set()
        await _settle()
        if view == "live":
            told = [event["data"] for event in ends.held()]
            assert [(end["backgroundEnd"], end.get("backgroundReason")) for end in told] == (
                [] if _expected(cause, view) == _OPEN else [_expected(cause, view)]
            )
            return
        if view == "fork after the end":
            fork = _fork(client)
        if fork is not None:
            assert _read(client, fork) == _expected(cause, view)
        assert _read(client) == _expected(cause, "reload")


async def test_work_reads_as_open_until_a_replaced_cli_exited(chat: tuple[TestClient, _MemStore]) -> None:
    """The next message ends a CLI that takes no second turn, and the row keeps its state until that end is known.

    Args:
        chat: The chat's owner and database.
    """
    client, store = chat
    _store_call(store, {"id": "w", "tool": "Bash", "status": "done", "payload": {"background": True}})
    ends = generalist_agent._TurnEnds(store.engine, "c-1")
    ends.release()
    async with _kept_work(ends) as entry:
        turn = asyncio.create_task(kept_clis.end_before_turn("s"))
        await asyncio.sleep(0.05)
        assert _read(client) == _OPEN
        entry.exits.set()
        await turn
        await _settle()
        assert _read(client) == ("lost", "next_message")


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("runs", _IN_SOURCE),
        (0, ("completed", None)),
        (2, ("failed", None)),
        (None, ("lost", None)),
        ("crash", ("lost", "app_closed")),
    ],
)
def test_a_fork_takes_the_end_of_a_skynet_command_that_is_known(
    chat: tuple[TestClient, _MemStore],
    monkeypatch: pytest.MonkeyPatch,
    code: int | str | None,
    expected: _End,
    shared: bool,
) -> None:
    """Both kinds of fork copy the end that the source knows, and a command with no record names no cause.

    Args:
        chat: The chat's owner and database.
        monkeypatch: Sets the chat's runner.
        code: The command's exit code, "runs", "crash", or ``None`` when no runner or record has it.
        expected: The end and its reason in the fork.
        shared: Whether a share link's reader makes the fork.
    """
    client, store = chat
    result = "Process running with session ID 1\nOutput:\n"
    _store_call(store, {"id": "w", "tool": "exec_command", "status": "done", "payload": {"result": result}})
    if code == "crash":
        # No live process has this pid.
        command_groups.remember_calls(2**30, ["w"])
        crash_app(2**30)
    elif code is not None:
        table = SessionTable()
        session = table.open()
        session.call_id = "w"
        if isinstance(code, int):
            session.finish(code)
        monkeypatch.setitem(host_shell._RUNNERS, "c-1", table)  # type: ignore[arg-type]
    if shared:
        cast(FastAPI, client.app).include_router(create_chat_share_router(job_store=store))
        token = client.put("/agent/conversations/c-1/sharing", json={"general_access": "anyone"}).json()["token"]
        reply = client.post(f"/agent/share/{token}/fork")
        assert reply.status_code == 200, reply.text
        fork = reply.json()["id"]
    else:
        fork = _fork(client)
    assert _read(client, fork) == expected
    with store._session_factory() as rows:
        stored = rows.query(AgentMessageModel).filter_by(conversation_id="c-1").one()
        assert "backgroundEnd" not in (stored.tool_calls or [])[0]["payload"]


def test_the_table_reads_the_real_reasons() -> None:
    """The app shows a text for the reason that a fork gives."""
    labels = Path(__file__).parents[4] / "frontend/src/shared/lib/subagent-transcript.ts"
    assert f"  {agent_history._LOST_SOURCE_CHAT}: " in labels.read_text(encoding="utf-8")
