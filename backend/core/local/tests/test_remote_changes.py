"""Tests for the changes and the background work that a paired phone sees (SKY-1731).

The calls are in real chat rows over in-memory SQLite, and the stops run
through the real stop route.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import threading
import time
import unicodedata
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...api.auth import AuthenticatedUser
from ...api.errors import DomainError
from ...api.routers import agent_history, generalist_agent
from ...config import settings
from ...service_gateway.agents import subagents
from ...service_gateway.agents.generalist import ApprovalRegistry, _ask_native_approval, approval_key
from ...service_gateway.agents.local_command_runner import CommandSession, SessionTable
from ...storage.models import AgentConversationModel, AgentMessageModel, Base
from ...storage.remote import RemoteDBJobStore
from .. import git_actions
from ..chat_providers.claude import file_changes as claude_changes
from ..chat_providers.codex import file_change_patch
from ..remote import turn_changes
from ..remote import turns as turns_module
from ..remote.handlers import changes as changes_handler
from ..remote.handlers import tasks as tasks_handler
from ..remote.handlers.changes import MAX_DIFF_BYTES, MAX_FILES, ChangeRefusedError, list_changes, read_diff
from ..remote.handlers.tasks import (
    MAX_ENDED,
    MAX_TEXT_CHARS,
    TaskRefusedError,
    chat_calls_reader,
    list_tasks,
    name_subagent,
    stop_task,
)
from ..remote.turn_changes import TurnFile
from ..remote.turns import live_turns
from . import test_remote_bridge as bridge_tests

_USER = AuthenticatedUser(username="alice@example.com", role="user", groups=())
_EDIT = "--- a/x\n+++ b/x\n@@ -1,2 +1,3 @@\n same\n-old\n+new\n+more\n"


class _SQLiteJobStore(RemoteDBJobStore):
    """RemoteDBJobStore on in-memory SQLite (skips the pgvector bootstrap)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def _change(path: str, change: str = "modify", diff: str = _EDIT, old_path: str = "") -> dict[str, Any]:
    """Build one stored change of a call.

    Args:
        path: The path that the CLI reported.
        change: The kind that the CLI reported.
        diff: The diff.
        old_path: The source of a move or a copy.

    Returns:
        The change.
    """
    return {"path": path, "change": change, "diff": diff, **({"oldPath": old_path} if old_path else {})}


def _call(call_id: str, tool: str = "Edit", status: str = "done", **payload: Any) -> dict[str, Any]:
    """Build one stored tool call.

    Args:
        call_id: The call's id.
        tool: The tool.
        status: The call's status.
        **payload: The fields of its payload.

    Returns:
        The call.
    """
    times = {"startedAt": 1_000, "endedAt": None if status == "running" else 2_000}
    return {"id": call_id, "tool": tool, "reason": "", "status": status, **times, "payload": payload}


def _edits(*changes: dict[str, Any]) -> list[dict[str, Any]]:
    """Put each change on its own call.

    Args:
        *changes: The changes, in order.

    Returns:
        The calls.
    """
    return [_call(f"edit-{index}", changes=[change]) for index, change in enumerate(changes)]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Make the folder of the chat, with a file beside it.

    Args:
        tmp_path: The test's folder.

    Returns:
        The chat's folder.
    """
    (tmp_path / "outside.txt").write_text("outside")
    chat = tmp_path / "project"
    (chat / "src").mkdir(parents=True)
    (chat / "src" / "app.py").write_text("same\nnew\nmore\n")
    return chat


def test_the_list_has_each_file_with_its_lines(folder: Path) -> None:
    """Show a path in the folder, never the full path, and add the lines of all edits of a file."""
    calls = _edits(
        _change(str(folder / "src" / "app.py")),
        _change("src/app.py"),
        _change("notes.md", "add", "--- /dev/null\n+++ b/notes.md\n@@ -0,0 +1 @@\n+hello\n"),
    )
    listed = list_changes(calls, folder)

    files = [
        {"path": "src/app.py", "change": "modified", "added_lines": 4, "deleted_lines": 2, "hidden": False},
        {"path": "notes.md", "change": "added", "added_lines": 1, "deleted_lines": 0, "hidden": False},
    ]
    assert listed == {"files": files, "truncated": False}
    diff = read_diff(calls, folder, "src/app.py")
    assert diff["diff"] == "\n".join(["@@ -1,2 +1,3 @@\n same\n-old\n+new\n+more"] * 2)
    assert (diff["file"], diff["truncated"]) == (files[0], False)
    assert str(folder) not in str([listed, diff])


def test_only_edits_that_happened_are_changes(folder: Path) -> None:
    """Leave out a refused edit and one that still waits for its approval."""
    calls = [
        _call("refused", status="error", changes=[_change("a.py")]),
        _call("waits", status="running", changes=[_change("b.py")]),
        _call("command", tool="exec_command", result="Process exited with code 0"),
    ]

    assert list_changes(calls, folder) == {"files": [], "truncated": False}


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "src/../../outside.txt",
        "{outside}",
        "/etc/passwd",
        ".",
        "",
        "link.txt",
        "linked/passwd",
        "inner-link.py",
        ".env",
        "src/.ENV.local",
        ".git/config",
        "deploy/server.PEM",
        ".ssh/id_ed25519",
        "ID_RSA",
        ".npmrc",
        "nul\0name",
    ],
)
def test_a_private_file_and_a_file_outside_are_refused(folder: Path, path: str) -> None:
    """Refuse the diff, and only count the file in the list."""
    (folder / "link.txt").symlink_to(folder.parent / "outside.txt")
    (folder / "linked").symlink_to("/etc")
    (folder / "inner-link.py").symlink_to(folder / "src" / "app.py")
    path = path.format(outside=folder.parent / "outside.txt")
    calls = _edits(_change(path), _change("src/app.py"))

    unnamed = {"path": "", "change": "modified", "added_lines": 0, "deleted_lines": 0, "hidden": True}
    [shown, hidden] = list_changes(calls, folder)["files"]
    assert (shown["path"], hidden) == ("src/app.py", unnamed)
    with pytest.raises(ChangeRefusedError, match="not_allowed"):
        read_diff(calls, folder, path)


@pytest.mark.parametrize("name", ["x" * 4097, "half\ud83d.txt", "byte\udc80.txt", "line\n"])
def test_a_name_that_the_contract_refuses_does_not_break_the_list(folder: Path, name: str) -> None:
    """Count such a file as hidden, also when it is only the old name of another file."""
    calls = _edits(_change(name), _change("src/app.py"), _change("new.py", "move", old_path=name))
    files = list_changes(calls, folder)["files"]

    assert [(file["path"], file["hidden"]) for file in files] == [("src/app.py", False), ("", True)]


def test_a_file_that_becomes_a_link_is_refused(folder: Path) -> None:
    """Check the path again at each read, so an old list gives no access."""
    calls = _edits(_change("src/app.py"))
    assert not list_changes(calls, folder)["files"][0]["hidden"]
    (folder / "src" / "app.py").unlink()
    (folder / "src" / "app.py").symlink_to("/etc/passwd")

    with pytest.raises(ChangeRefusedError, match="not_allowed"):
        read_diff(calls, folder, "src/app.py")


@pytest.mark.parametrize("change", ["move", "copy"])
def test_a_new_name_does_not_show_a_private_file(folder: Path, change: str) -> None:
    """Keep the text of an ``.env`` file private after a move or a copy, also with later edits."""
    calls = _edits(
        _change("notes.txt", change, old_path=".env"),
        _change("notes.txt"),
        _change("b.txt", "move", old_path="notes.txt"),
    )

    assert _shown(calls, folder) == ({}, 1)
    for path in ("notes.txt", "b.txt"):
        with pytest.raises(ChangeRefusedError, match="not_allowed"):
            read_diff(calls, folder, path)


def _shown(calls: list[dict[str, Any]], folder: Path) -> tuple[dict[str, tuple[str, str | None, int]], int]:
    """Read the list in a short form, and check that each diff has the lines of its entry.

    Args:
        calls: The calls.
        folder: The chat's folder.

    Returns:
        The change, old path and added lines by path, and the number of hidden files.
    """
    listed = list_changes(calls, folder)["files"]
    shown = [file for file in listed if not file["hidden"]]
    for file in shown:
        assert read_diff(calls, folder, file["path"])["diff"].count("\n+") == file["added_lines"]
    files = {file["path"]: (file["change"], file.get("old_path"), file["added_lines"]) for file in shown}
    return files, len(listed) - len(shown)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # A move over a file that the chat edited, made or deleted keeps the lines of both.
        ([("b", "modify"), ("a", "modify"), ("b", "move", "a")], {"b": ("renamed", "a", 6)}),
        ([("b", "add"), ("a", "modify"), ("b", "move", "a")], {"b": ("renamed", "a", 6)}),
        ([("b", "delete"), ("b", "move", "a")], {"b": ("renamed", "a", 4)}),
        # A new file that replaces a present one is an edit of that one.
        ([("b", "modify"), ("tmp", "add"), ("b", "move", "tmp")], {"b": ("modified", None, 6)}),
        ([("b", "add"), ("tmp", "add"), ("b", "move", "tmp")], {"b": ("added", None, 6)}),
        # The file that had the name before is gone, under its own old name.
        ([("b", "move", "c"), ("b", "move", "a")], {"c": ("deleted", None, 2), "b": ("renamed", "a", 2)}),
        (
            [("b", "move", "c"), ("c", "add"), ("b", "move", "a")],
            {"c": ("modified", None, 4), "b": ("renamed", "a", 2)},
        ),
        # Repeated moves, also back over a new file.
        ([("b", "move", "a"), ("c", "move", "b")], {"c": ("renamed", "a", 4)}),
        ([("b", "move", "a"), ("a", "add"), ("a", "move", "b")], {"a": ("modified", None, 6)}),
        ([("a", "move", "a")], {"a": ("modified", None, 2)}),
        # A deletion, and a new file after it.
        ([("b", "move", "a"), ("b", "delete")], {"a": ("deleted", None, 4)}),
        ([("b", "move", "a"), ("b", "delete"), ("b", "add")], {"a": ("deleted", None, 4), "b": ("added", None, 2)}),
        ([("a", "add"), ("a", "delete"), ("a", "add")], {"a": ("added", None, 6)}),
        ([("a", "delete"), ("a", "add")], {"a": ("modified", None, 4)}),
        ([("b", "move", "a"), ("a", "add")], {"b": ("renamed", "a", 2), "a": ("added", None, 2)}),
        ([("a", "modify"), ("b", "copy", "a")], {"a": ("modified", None, 2), "b": ("added", None, 2)}),
    ],
)
@pytest.mark.parametrize("full", [False, True])
def test_moves_and_deletions_lose_no_lines(
    folder: Path, changes: list[tuple[str, ...]], expected: dict[str, tuple[str, str | None, int]], full: bool
) -> None:
    """Follow each file from its name before the chat, with one or both forms of the paths."""

    def form(index: int, path: str) -> str:
        """Use the full path for every second change when ``full`` is set.

        Args:
            index: The place of the change.
            path: The path in the folder.

        Returns:
            The path as a CLI reports it.
        """
        return str(folder / path) if full and index % 2 else path

    calls = _edits(
        *(
            _change(form(index, path), kind, old_path=form(index + 1, old[0]) if old else "")
            for index, (path, kind, *old) in enumerate(changes)
        )
    )

    assert _shown(calls, folder) == (expected, 0)


@pytest.mark.parametrize(
    ("changes", "expected", "hidden"),
    [
        # A public file that becomes private leaves its old name.
        ([("a", "modify"), (".env", "move", "a")], {}, 1),
        ([("a", "modify"), (".env", "move", "a"), ("a", "add")], {"a": ("added", None, 2)}, 1),
        ([("a", "modify"), (".env", "copy", "a")], {"a": ("modified", None, 2)}, 1),
        # A private file stays one hidden file under each new name, also over a public one.
        ([(".env", "modify"), ("a", "move", ".env"), ("b", "move", "a")], {}, 1),
        ([("a", "modify"), ("a", "move", ".env"), ("a", "modify")], {}, 1),
        ([("a", "copy", ".env")], {}, 1),
        ([("b", "move", "c"), ("b", "move", ".env")], {"c": ("deleted", None, 2)}, 1),
        ([("a", "move", ".env"), ("a", "delete"), ("a", "add")], {}, 1),
        # Both forms of a path name one file.
        ([(".env", "modify"), ("{folder}/.env", "modify")], {}, 1),
        ([("../x", "modify"), ("{folder}/../x", "modify")], {}, 1),
        ([("a", "modify"), ("src/../a", "modify")], {}, 1),
    ],
)
def test_a_private_file_counts_once(
    folder: Path, changes: list[tuple[str, ...]], expected: dict[str, tuple[str, str | None, int]], hidden: int
) -> None:
    """Keep the list and the count right when a file becomes private or was private before."""
    calls = _edits(*(_change(path.format(folder=folder), kind, old_path="".join(old)) for path, kind, *old in changes))

    assert _shown(calls, folder) == (expected, hidden)


def test_a_file_that_the_chat_did_not_change_is_not_found(folder: Path) -> None:
    """Give no other file of the folder."""
    (folder / "README.md").write_text("text")

    with pytest.raises(ChangeRefusedError, match="not_found"):
        read_diff(_edits(_change("src/app.py")), folder, "README.md")


def test_a_folder_behind_a_link_works(folder: Path) -> None:
    """Accept the paths of a CLI that runs in the real folder, when the chat names a link to it."""
    alias = folder.parent / "alias"
    alias.symlink_to(folder)
    calls = _edits(_change(str(folder / "a.py")), _change(str(alias / "b.py")))

    assert [file["path"] for file in list_changes(calls, alias)["files"]] == ["a.py", "b.py"]


def test_the_kind_of_a_change_covers_all_edits(folder: Path) -> None:
    """Follow a file over a rename, a deletion and a new start."""
    rename = file_change_patch("old.py", {"type": "update", "move_path": "new.py"}, "@@ -1 +1 @@\n-a\n+b\n")
    calls = _edits(
        _change("old.py"),
        _change("new.py", "modify", rename, old_path="old.py"),
        _change("gone.py", "delete", file_change_patch("gone.py", {"type": "delete"}, "one\ntwo\n")),
        _change("again.py", "delete", ""),
        _change("again.py", "add"),
        _change("draft.py", "add"),
        _change("final.py", "move", "", old_path="draft.py"),
        _change("there.py", "move", "", old_path="back.py"),
        _change("back.py", "move", "", old_path="there.py"),
    )

    shown = {file["path"]: file for file in list_changes(calls, folder)["files"]}
    kinds = {path: (file["change"], file.get("old_path")) for path, file in shown.items()}
    assert kinds == {
        "new.py": ("renamed", "old.py"),
        "gone.py": ("deleted", None),
        "again.py": ("modified", None),
        "final.py": ("added", None),
        "back.py": ("modified", None),
    }
    assert (shown["new.py"]["added_lines"], shown["new.py"]["deleted_lines"]) == (3, 2)
    assert (shown["gone.py"]["added_lines"], shown["gone.py"]["deleted_lines"]) == (0, 2)


def test_a_line_that_looks_like_a_header_stays_in_the_diff(folder: Path) -> None:
    """Read a hunk by its counts, and drop only the real file headers."""
    text = file_change_patch(str(folder / "q.sql"), {"type": "add"}, "-- a/comment\n++ b\n@@ -1 +1 @@\nlast")
    diff = read_diff(_edits(_change("q.sql", "add", text)), folder, "q.sql")

    assert diff["file"]["added_lines"] == 4
    assert diff["diff"].split("\n") == [
        "@@ -0,0 +1,4 @@",
        "+-- a/comment",
        "+++ b",
        "+@@ -1 +1 @@",
        "+last",
        "\\ No newline at end of file",
    ]


def test_a_new_file_of_claude_code_shows_its_hebrew_text(folder: Path) -> None:
    """Keep Hebrew text as it is."""
    result = {"type": "create", "filePath": str(folder / "שלום.md"), "content": "שלום\nעולם\n"}
    [change] = claude_changes("Write", result)
    diff = read_diff(_edits(_change(change.path, change.change, change.diff)), folder, "שלום.md")

    assert (diff["file"]["change"], diff["file"]["added_lines"], diff["diff"]) == (
        "added",
        2,
        "@@ -0,0 +1,2 @@\n+שלום\n+עולם",
    )


@pytest.mark.parametrize(
    ("diff", "note"),
    [
        ("diff --git a/x.png b/x.png\nBinary files a/x.png and b/x.png differ\n", "binary"),
        ("diff --git a/x.png b/x.png\nGIT binary patch\nliteral 3\nabc\n", "binary"),
        ("@@ -0,0 +1 @@\n+\0PNG\n", "binary"),
        ("", "no_diff"),
    ],
)
def test_a_file_with_no_lines_says_why(folder: Path, diff: str, note: str) -> None:
    """Send no bytes of a binary file, and tell when the CLI reported no diff."""
    calls = _edits(_change("x.png", "modify", diff))

    assert list_changes(calls, folder)["files"][0]["note"] == note
    assert read_diff(calls, folder, "x.png")["diff"] == ""


def test_the_list_stops_at_300_files_and_says_so(folder: Path) -> None:
    """Send the first files. The other ones have a diff too."""
    calls = _edits(*(_change(f"f{index}.py") for index in range(MAX_FILES + 5)))
    listed = list_changes(calls, folder)

    assert MAX_FILES == 300
    assert [file["path"] for file in listed["files"]] == [f"f{index}.py" for index in range(300)]
    assert listed["truncated"] is True
    assert read_diff(calls, folder, "f304.py")["file"]["added_lines"] == 2


@pytest.mark.parametrize("line", ["+שלום " + "x" * 90, "+" + "ש" * MAX_DIFF_BYTES])
def test_a_diff_stops_at_256_kb_and_says_so(folder: Path, line: str) -> None:
    """Send the first part, in whole lines when a line fits."""
    count = 4_000
    calls = _edits(_change("big.txt", "add", f"@@ -0,0 +1,{count} @@\n" + f"{line}\n" * count))
    diff = read_diff(calls, folder, "big.txt")

    assert MAX_DIFF_BYTES == 256 * 1024
    assert MAX_DIFF_BYTES // 2 < len(diff["diff"].encode()) <= MAX_DIFF_BYTES
    assert (diff["truncated"], diff["file"]["added_lines"]) == (True, count)
    assert "\ufffd" not in diff["diff"]
    shown = diff["diff"].split("\n")[1:]
    assert all(line.startswith(part) for part in shown)
    assert len(shown) == 1 or set(shown) == {line}


@pytest.fixture
def computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """Build a computer with two chats, over the real chat and stop routes.

    Args:
        monkeypatch: Sets local mode and gives each chat its own command table.
        tmp_path: The local state folder.

    Returns:
        ``read`` (the reader of the calls), ``stop`` (the stop route's function), ``save`` (stores a reply),
        ``tables`` (the commands by chat) and ``killed`` (the ids of the ended commands).
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    store = _SQLiteJobStore()
    tables = {"chat-1": SessionTable(), "chat-2": SessionTable()}
    killed: list[str | None] = []

    def _end(session: CommandSession) -> None:
        """End a command as its process group's end does.

        Args:
            session: The command.
        """
        killed.append(session.call_id)
        session.finish(143)

    for table in tables.values():
        monkeypatch.setattr(table, "_end", _end)
    for module in (agent_history, generalist_agent):
        monkeypatch.setattr(module, "command_tables", lambda chat: [tables[chat]])

    with Session(store.engine) as session:
        session.add_all(AgentConversationModel(id=chat, username=_USER.username, title=chat) for chat in tables)
        session.add(AgentConversationModel(id="other", username="bob@example.com", title="other"))
        session.commit()

    def save(chat: str, *calls: dict[str, Any]) -> None:
        """Store a reply with its calls.

        Args:
            chat: The chat.
            *calls: The calls.
        """
        with Session(store.engine) as session:
            reply = AgentMessageModel(
                conversation_id=chat, role="assistant", content="", tool_calls=list(calls), created_at=datetime.now(UTC)
            )
            session.add(reply)
            session.commit()

    routes = generalist_agent.create_generalist_agent_router(job_store=store).routes
    stop = next(route.endpoint for route in routes if isinstance(route, APIRoute) and route.name == "stop_subagent")
    return SimpleNamespace(
        read=chat_calls_reader(store, _USER), stop=stop, save=save, tables=tables, killed=killed, store=store
    )


def _command(computer: SimpleNamespace, chat: str, call_id: str, output: str = "") -> dict[str, Any]:
    """Start a command that its call left running.

    Args:
        computer: The computer.
        chat: The chat.
        call_id: The call.
        output: What the command wrote after its call returned.

    Returns:
        The call, as the chat stores it.
    """
    session = computer.tables[chat].open()
    session.call_id = call_id
    session.left_running = True
    session.append(output)
    result = f"Wall time: 1.000 seconds\nProcess running with session ID {session.id}\nOutput:\nstarting"
    return _call(call_id, "exec_command", arguments={"cmd": f"npm run {call_id}\necho"}, result=result)


async def _stop(computer: SimpleNamespace, chat: str, task_id: str) -> dict[str, Any]:
    """Stop a task as the phone does.

    Args:
        computer: The computer.
        chat: The chat that the command names.
        task_id: The task.

    Returns:
        The answer.
    """
    return await stop_task(computer.read(chat), chat, task_id, user=_USER, stop=computer.stop)


def test_the_list_has_each_task_with_its_state(computer: SimpleNamespace) -> None:
    """Show subagents and commands: running ones first, then the newest, with the last line of each."""
    transcript = [{"kind": "text", "text": "Reading.\nFound it\n", "at": 1, "end": 1, "tools": 0}]
    computer.save(
        "chat-1",
        _call("sub", "subagent", kind="subagent", arguments={"title": "Find the bug"}, result="Report\nAll good"),
        _command(computer, "chat-1", "dev", "\x1b[32mready\x1b[0m\n10%\r100%\n"),
        _call("lost", "Bash", arguments={"command": "sleep 9", "run_in_background": True}, result="launched"),
        _call("edit", changes=[_change("a.py")]),
        _call("asks", "Bash", "running", arguments={"command": "make", "run_in_background": True}),
    )
    events = [
        {"event": "tool_start", "data": {"id": "live", "tool": "Task", "kind": "subagent", "stoppable": True}},
        {"event": "message_patch", "data": {"chunk": transcript[0]["text"], "parent_id": "live"}},
    ]
    listed = list_tasks(computer.read("chat-1", events))

    tasks = {task["task_id"]: task for task in listed["tasks"]}
    assert list(tasks) == ["live", "dev", "lost", "sub"]
    assert [task["state"] for task in listed["tasks"]] == ["running", "running", "lost", "done"]
    assert listed["truncated"] is False
    assert (tasks["live"]["kind"], tasks["live"]["last_line"], tasks["live"]["stoppable"]) == (
        "subagent",
        "Found it",
        True,
    )
    assert (tasks["dev"]["title"], tasks["dev"]["last_line"]) == ("npm run dev", "100%")
    assert (tasks["dev"]["kind"], tasks["dev"]["started_at"]) == ("command", 1_000)
    assert (tasks["sub"]["title"], tasks["sub"]["last_line"]) == ("Find the bug", "All good")
    assert tasks["sub"]["stoppable"] is False


def test_the_calls_of_a_running_turn_are_there_before_the_reply(computer: SimpleNamespace, folder: Path) -> None:
    """Read a diff and a command's end during a turn, and count a stored call once."""
    computer.save("chat-1", *_edits(_change("a.py")))
    events = [
        {"event": "tool_start", "data": {"id": "edit-0", "tool": "Edit"}},
        {"event": "tool_end", "data": {"id": "edit-0", "status": "ok", "changes": [_change("a.py")]}},
        {"event": "tool_start", "data": {"id": "e2", "tool": "Edit"}},
        {"event": "tool_end", "data": {"id": "e2", "status": "ok", "changes": [_change("b.py")]}},
        {"event": "tool_start", "data": {"id": "bg", "tool": "Bash", "arguments": {"command": "make"}}},
        {"event": "tool_end", "data": {"id": "bg", "status": "ok", "result": "", "background": True}},
        {"event": "background_end", "data": {"id": "bg", "outcome": "failed", "backgroundOutput": "no rule"}},
    ]
    calls = computer.read("chat-1", events)

    assert [(file["path"], file["added_lines"]) for file in list_changes(calls, folder)["files"]] == [
        ("a.py", 2),
        ("b.py", 2),
    ]
    [task] = list_tasks(calls)["tasks"]
    assert (task["title"], task["state"], task["last_line"]) == ("make", "failed", "no rule")


def test_old_tasks_are_left_out_and_the_list_says_so(computer: SimpleNamespace) -> None:
    """Keep every running task and the newest ended ones, and cut a long line."""
    ended = [_call(f"s{index}", "subagent", result="x" * 999) for index in range(MAX_ENDED + 1)]
    computer.save("chat-1", _command(computer, "chat-1", "dev"), *ended)
    listed = list_tasks(computer.read("chat-1", ()))

    assert [task["task_id"] for task in listed["tasks"][:2]] == ["dev", f"s{MAX_ENDED}"]
    assert (len(listed["tasks"]), listed["truncated"]) == (MAX_ENDED + 1, True)
    assert len(listed["tasks"][1]["last_line"]) == MAX_TEXT_CHARS


async def test_stop_ends_only_the_named_task(computer: SimpleNamespace) -> None:
    """Stop one command, and leave the other commands of this chat and of another chat."""
    calls = [_command(computer, "chat-1", "one"), _command(computer, "chat-1", "two")]
    computer.save("chat-1", *calls)
    computer.save("chat-2", _command(computer, "chat-2", "three"))

    assert await _stop(computer, "chat-1", "one") == {"state": "stopped"}
    assert computer.killed == ["one"]
    states = {task["task_id"]: task["state"] for task in list_tasks(computer.read("chat-1", ()))["tasks"]}
    assert states == {"two": "running", "one": "stopped"}
    # A second Stop does nothing again.
    assert await _stop(computer, "chat-1", "one") == {"state": "stopped"}
    assert computer.killed == ["one"]


async def test_stop_refuses_a_task_of_another_chat(computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a running subagent of a chat that the command does not name; the route alone would stop it."""
    asked: list[str] = []

    class _Stops:
        """The running subagents of the whole computer."""

        def stop(self, call_id: str, owner: str) -> tuple[Literal["stopped"], Literal["cancelled"]]:
            """Record a stop.

            Args:
                call_id: The subagent's call.
                owner: The user.

            Returns:
                The confirmed end.
            """
            asked.append(call_id)
            return "stopped", "cancelled"

    monkeypatch.setattr(generalist_agent, "get_subagent_stops", _Stops)
    computer.save("chat-2", _call("sub", "Task", kind="subagent", background=True, stoppable=True, late=True))
    monkeypatch.setattr(agent_history, "open_late_calls", lambda chat: {"sub"})

    with pytest.raises(TaskRefusedError, match="not_found"):
        await _stop(computer, "chat-1", "sub")
    assert asked == []
    assert await _stop(computer, "chat-2", "sub") == {"state": "stopped"}
    assert asked == ["sub"]


async def test_stop_says_when_it_did_not_work(computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never say stopped for a task that its CLI cannot stop, or that did not end in time."""
    fixed = _call("fixed", "subagent", "running", kind="subagent", stoppable=False)
    monkeypatch.setattr(computer.tables["chat-1"], "stop_and_wait", lambda _session, _reason: False)
    calls = [fixed, _command(computer, "chat-1", "slow")]

    for task_id, code in (("fixed", "cannot_stop"), ("slow", "not_confirmed")):
        with pytest.raises(TaskRefusedError, match=code):
            await stop_task(calls, "chat-1", task_id, user=_USER, stop=computer.stop)


def test_a_call_that_the_contract_refuses_does_not_break_the_list() -> None:
    """Leave out an id that no command can name, and send no half of a surrogate pair."""
    calls = [_call("bad id", "subagent"), _call("x" * 201, "subagent"), _call("good", "subagent", result="\ud83d end")]
    [task] = list_tasks(calls)["tasks"]

    assert (task["task_id"], task["last_line"]) == ("good", "? end")


def test_a_chat_of_another_user_is_refused(computer: SimpleNamespace) -> None:
    """Read the calls with the access check of the present chat route."""
    with pytest.raises(DomainError):
        computer.read("other", ())


async def test_a_subagent_approval_reaches_the_phone_and_its_answer_reaches_the_right_call() -> None:
    """Name the subagent on its card only, and let each answer end only the call that it names."""
    registry = ApprovalRegistry()
    events: list[dict[str, Any]] = []
    shown = asyncio.Event()

    def show(event: dict[str, Any]) -> None:
        """Keep an event, and tell when all three cards are there.

        Args:
            event: The event.
        """
        events.append(event)
        if len(events) == 3:
            shown.set()

    emit = subagents.tag_parent(show)

    async def ask(card_id: str, parent: str | None) -> tuple[bool, str]:
        """Ask for one command as a subagent's turn does.

        Args:
            card_id: The id of the card.
            parent: The subagent's call, or ``None`` for the main agent.

        Returns:
            The answer that the call got.
        """
        subagents._PARENT_CALL.set(parent)
        card = {"id": card_id, "tool": "command", "kind": "command", "arguments": {"command": "make"}}
        return await _ask_native_approval(registry, emit, _USER.username, card)

    waits = {
        card: asyncio.create_task(ask(card, parent)) for card, parent in (("c1", "s1"), ("c2", "s2"), ("c3", None))
    }
    await asyncio.wait_for(shown.wait(), 5)
    calls = [
        _call("s1", "subagent", "running", kind="subagent", arguments={"title": "Tests"}),
        _call("s2", "subagent", "running", kind="subagent", arguments={"task": "Docs\nmore"}),
    ]
    cards = {event["data"]["id"]: name_subagent(calls, event)["data"] for event in events}

    assert cards["c1"]["subagent"] == {"id": "s1", "name": "Tests"}
    assert cards["c2"]["subagent"] == {"id": "s2", "name": "Docs"}
    assert "subagent" not in cards["c3"]
    assert registry.resolve(approval_key(cards["c2"]["id"], _USER.username), True)
    assert await waits["c2"] == (True, "once")
    assert not waits["c1"].done()
    assert not waits["c3"].done()
    assert registry.resolve(approval_key(cards["c1"]["id"], _USER.username), False)
    assert await waits["c1"] == (False, "once")
    assert not waits["c3"].done()
    waits["c3"].cancel()


def test_a_card_of_a_script_names_its_subagent() -> None:
    """Go up from a script to the subagent that runs it, and change no other event."""
    calls = [
        _call("s1", "subagent", "running", kind="subagent", arguments={"title": "Tests"}),
        _call("script", "run_code", "running", kind="code", parentId="s1"),
        _call("loop", "run_code", "running", kind="code", parentId="loop"),
    ]

    def named(name: str, parent: str) -> Any:
        """Return the subagent that an event gets.

        Args:
            name: The event's name.
            parent: The row that the event names.

        Returns:
            The subagent, or ``None``.
        """
        return name_subagent(calls, {"event": name, "data": {"id": "c", "parent_id": parent}})["data"].get("subagent")

    assert named("user_input_request", "script") == {"id": "s1", "name": "Tests"}
    assert named("tool_start", "s1") is None
    assert named("pending_approval", "loop") is None
    assert named("pending_approval", "unknown") is None


# The computer with its bridge, its relay in memory and its chats.
world = bridge_tests.world


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let ``world`` take the real handlers. A test asks for this before ``world``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    stub = bridge_tests.stub_module
    real = {"changes": changes_handler, "tasks": tasks_handler}
    monkeypatch.setattr(bridge_tests, "stub_module", lambda name: real.get(name) or stub(name))


def _store_reply(world: bridge_tests.World, chat: str, *calls: dict[str, Any]) -> None:
    """Store a reply with its calls.

    Args:
        world: The computer.
        chat: The chat.
        *calls: The calls.
    """
    with Session(world.engine) as session, session.begin():
        reply = AgentMessageModel(
            conversation_id=chat, role="assistant", content="", tool_calls=list(calls), created_at=datetime.now(UTC)
        )
        session.add(reply)


async def test_a_phone_reads_the_changes_of_its_chat(built: None, world: bridge_tests.World) -> None:
    """Send the list and one diff over the bridge, and refuse a private file and a file outside the folder."""
    outside = world.project.parent / "outside.txt"
    outside.write_text("outside")
    (world.project / "link.txt").symlink_to(outside)
    private = [".env", str(outside), "link.txt", "keys/id_rsa"]
    _store_reply(world, bridge_tests.CHAT, *_edits(_change("שלום.md"), *(_change(path) for path in private)))
    phone = await world.phone()

    listed = await phone.ask("changes.list", {}, chat=bridge_tests.CHAT)
    assert [(file["path"], file["hidden"]) for file in listed["body"]["files"]] == [("שלום.md", False)] + [
        ("", True)
    ] * 4
    read = await phone.ask("changes.diff", {"path": "שלום.md"}, chat=bridge_tests.CHAT)
    assert (read["code"], read["body"]["diff"]) == ("ok", "@@ -1,2 +1,3 @@\n same\n-old\n+new\n+more")
    for path in (".env", "link.txt", "keys/id_rsa"):
        refused = await phone.ask("changes.diff", {"path": path}, chat=bridge_tests.CHAT)
        assert (path, refused["code"], refused["reason"], refused["body"]) == (path, "not_allowed", "private", {})
    missing = await phone.ask("changes.diff", {"path": "other.md"}, chat=bridge_tests.CHAT)
    assert missing["code"] == "not_found"


async def test_each_file_of_the_list_opens_its_diff(built: None, world: bridge_tests.World) -> None:
    """Send the diff of a file whose name is not safe on each system, and keep the other refusals."""
    names = ["aux.c", "src/con.py", "~x", "src/a:b.txt", "end."]
    _store_reply(world, bridge_tests.CHAT, *_edits(*(_change(name) for name in names), _change("x" * 5000)))
    phone = await world.phone()

    listed = await phone.ask("changes.list", {}, chat=bridge_tests.CHAT)
    assert [file["path"] for file in listed["body"]["files"]] == [*names, ""]
    for name in names:
        read = await phone.ask("changes.diff", {"path": name}, chat=bridge_tests.CHAT)
        assert (name, read["code"], read["body"].get("file", {}).get("path")) == (name, "ok", name)
    for name, code in (("~/.ssh/id_rsa", "not_allowed"), ("aux.h", "not_found")):
        assert (await phone.ask("changes.diff", {"path": name}, chat=bridge_tests.CHAT))["code"] == code


async def test_a_long_diff_reaches_the_phone(built: None, world: bridge_tests.World) -> None:
    """Send the largest diff, which is longer than one message."""
    line = '+"' + "ש" * 60
    _store_reply(
        world, bridge_tests.CHAT, *_edits(_change("a.txt", "add", "@@ -0,0 +1,9000 @@\n" + f"{line}\n" * 9_000))
    )
    read = await (await world.phone()).ask("changes.diff", {"path": "a.txt"}, chat=bridge_tests.CHAT)

    assert (read["code"], read["body"]["truncated"]) == ("ok", True)
    assert MAX_DIFF_BYTES - 200 < len(read["body"]["diff"].encode()) <= MAX_DIFF_BYTES


@pytest.mark.parametrize("chat", [bridge_tests.OUTSIDE, bridge_tests.TAKEN])
async def test_a_chat_that_the_phone_may_not_see_shows_nothing(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch, chat: str
) -> None:
    """Refuse each command for a chat outside the approved folders, and for one that the person took out."""
    stopped: list[str] = []
    monkeypatch.setattr(tasks_handler, "stop_task", lambda *_args, **_named: stopped.append("task"))
    _store_reply(world, chat, *_edits(_change("a.py")), _call("sub", "subagent", kind="subagent"))
    phone = await world.phone()

    for command, body in {
        "changes.list": {},
        "changes.diff": {"path": "a.py"},
        "tasks.list": {},
        "tasks.stop": {"task_id": "sub"},
    }.items():
        answer = await phone.ask(command, body, chat=chat)
        assert answer["code"] != "ok", command
        assert answer["body"] == {}, command
    assert stopped == []


async def test_a_phone_lists_and_stops_the_tasks_of_its_chat(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End one command over the bridge, and answer each other stop with its reason."""
    table = SessionTable()
    killed: list[str | None] = []

    def end(session: CommandSession) -> None:
        """End a command as its process group's end does.

        Args:
            session: The command.
        """
        killed.append(session.call_id)
        session.finish(143)

    monkeypatch.setattr(table, "_end", end)
    for module in (agent_history, generalist_agent):
        monkeypatch.setattr(module, "command_tables", lambda chat: [table] if chat == bridge_tests.CHAT else [])
    computer = SimpleNamespace(tables={bridge_tests.CHAT: table})
    _store_reply(
        world,
        bridge_tests.CHAT,
        _command(computer, bridge_tests.CHAT, "one"),
        _command(computer, bridge_tests.CHAT, "two"),
        _call("ended", "subagent", kind="subagent", arguments={"title": "Tests"}),
        _command(computer, bridge_tests.CHAT, "script/0"),
        _command(computer, bridge_tests.CHAT, "call_1|fc_2+/x="),
    )
    phone = await world.phone()

    listed = await phone.ask("tasks.list", {}, chat=bridge_tests.CHAT)
    assert {task["task_id"]: task["state"] for task in listed["body"]["tasks"]} == {
        "one": "running",
        "two": "running",
        "ended": "done",
        "script/0": "running",
        "call_1|fc_2+/x=": "running",
    }
    stopped = await phone.ask("tasks.stop", {"task_id": "one"}, chat=bridge_tests.CHAT)
    assert (stopped["code"], stopped["body"], killed) == ("ok", {"state": "stopped"}, ["one"])
    for task_id in ("script/0", "call_1|fc_2+/x="):
        stopped = await phone.ask("tasks.stop", {"task_id": task_id}, chat=bridge_tests.CHAT)
        assert (stopped["code"], stopped["body"], killed.pop()) == ("ok", {"state": "stopped"}, task_id)
    assert (await phone.ask("tasks.stop", {"task_id": "none"}, chat=bridge_tests.CHAT))["code"] == "not_found"
    monkeypatch.setattr(table, "stop_and_wait", lambda _session, _reason: False)
    slow = await phone.ask("tasks.stop", {"task_id": "two"}, chat=bridge_tests.CHAT)
    assert (slow["code"], slow["reason"]) == ("failed", "not_confirmed")
    assert killed == ["one"]


async def test_a_running_turn_shows_its_changes_and_names_the_subagent_that_asks(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read the calls of the running turn over the bridge, and put the subagent's name on its card."""
    release = asyncio.Event()

    async def run(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Edit a file, start a subagent, ask as this subagent, and wait for the test."""
        yield {"event": "tool_start", "data": {"id": "e1", "tool": "Edit"}}
        yield {"event": "tool_end", "data": {"id": "e1", "status": "ok", "changes": [_change("live.py")]}}
        arguments = {"title": "Tests"}
        yield {"event": "tool_start", "data": {"id": "s1", "tool": "Task", "kind": "subagent", "arguments": arguments}}
        card = {"id": "c1", "tool": "exec_command", "kind": "command", "arguments": {"command": "make"}}
        yield {"event": "pending_approval", "data": {**card, "parent_id": "s1"}}
        await release.wait()
        yield {"event": "done", "data": {"assistant_message": "ok", "model": bridge_tests.MODEL}}

    monkeypatch.setattr(generalist_agent, "run_generalist_agent", run)
    phone = await world.phone()
    desk = world.desk()
    turn = await world.turn()
    await bridge_tests.until(lambda: len(turn.events) >= 4)

    changes = await phone.ask("changes.list", {}, chat=bridge_tests.CHAT)
    assert [file["path"] for file in changes["body"]["files"]] == ["live.py"]
    assert changes["body"]["truncated"] is False
    tasks = await phone.ask("tasks.list", {}, chat=bridge_tests.CHAT)
    assert [(task["title"], task["state"]) for task in tasks["body"]["tasks"]] == [("Tests", "running")]
    turn.dropped = 1
    for command, body in (("changes.list", {}), ("tasks.list", {}), ("changes.diff", {"path": "live.py"})):
        assert (await phone.ask(command, body, chat=bridge_tests.CHAT))["body"]["truncated"] is True, command
    turn.dropped = 0
    # The relay of a turn puts the name on the card before a phone or the desk gets it.
    assert turn.approvals["c1"]["subagent"] == {"id": "s1", "name": "Tests"}
    release.set()
    await desk.close()


def test_a_task_from_before_a_restart_is_lost_and_not_running(
    computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Show a command as lost when the app that started it is gone, because nobody can say how it ended."""
    computer.save("chat-1", _command(computer, "chat-1", "dev", "ready\n"))
    [task] = list_tasks(computer.read("chat-1", ()))["tasks"]
    assert (task["task_id"], task["state"], task["stoppable"]) == ("dev", "running", True)

    # A new process starts with empty tables.
    computer.tables["chat-1"] = SessionTable()
    [task] = list_tasks(computer.read("chat-1", ()))["tasks"]
    assert (task["task_id"], task["state"], task["stoppable"]) == ("dev", "lost", False)


def _git(folder: Path, *args: str) -> str:
    """Run Git as a command of a chat does.

    Args:
        folder: The folder.
        *args: The arguments.

    Returns:
        The output.
    """
    names = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *names, *args], cwd=folder, check=True, capture_output=True, text=True)
    return done.stdout


def _repository(folder: Path, **files: str) -> None:
    """Make a repository with one commit.

    Args:
        folder: Its folder.
        **files: More content by file name, without its ``.txt``.
    """
    _git(folder, "init", "-q", "-b", "main")
    for name, text in {"base": "base\n", **files}.items():
        (folder / f"{name}.txt").write_text(text)
    (folder / ".gitignore").write_text("*.log\n")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "first")


def _working(*steps: Callable[[], Any]) -> Any:
    """Build a CLI turn whose commands change files and that reports no edit.

    Args:
        *steps: What the commands do.

    Returns:
        The script for ``World.script``.
    """

    async def script(config: Any, provider: Any) -> AsyncIterator[Any]:
        """Do the steps, and answer."""
        for step in steps:
            step()
        async for event in bridge_tests.finish_turn(config, provider):
            yield event

    return script


async def _send(world: bridge_tests.World, phone: Any, chat: str = bridge_tests.CHAT) -> dict[str, Any]:
    """Run one turn to its end, and read the list.

    Args:
        world: The computer.
        phone: The phone.
        chat: The chat.

    Returns:
        The body of ``changes.list``.
    """
    sent = await phone.ask("chats.send", {"client_turn_id": uuid4().hex, "text": "go"}, chat=chat)
    assert sent["code"] == "ok"
    await bridge_tests.until(lambda: not live_turns.running(chat) and len(world.messages(chat)) % 2 == 0)
    return (await phone.ask("changes.list", {}, chat=chat))["body"]


def _seen(listed: dict[str, Any]) -> list[tuple[str, str]]:
    """Read the files of a list that nobody reported.

    Args:
        listed: The body of ``changes.list``.

    Returns:
        The path and the change of each.
    """
    return [(file["path"], file["change"]) for file in listed["files"] if file.get("during_turn")]


async def test_the_list_has_the_files_that_a_command_changed(built: None, world: bridge_tests.World) -> None:
    """Compare the content before and after a turn, also over a commit, and never claim the author or the lines."""
    project = world.project
    _repository(project, gone="g\n", dirty="d\n", kept="k\n", staged="s\n")
    for name in ("dirty", "kept", "staged"):
        (project / f"{name}.txt").write_text("mine\n")

    def commit() -> None:
        """Commit a file that was dirty before the turn, and one that the turn makes."""
        (project / "committed.txt").write_text("c\n")
        _git(project, "add", "staged.txt", "committed.txt")
        _git(project, "commit", "-qm", "second")

    world.script = _working(
        lambda: (project / "base.txt").write_text("changed\n"),
        lambda: (project / "dirty.txt").write_text("more\n"),
        (project / "gone.txt").unlink,
        lambda: (project / "שלום.txt").write_text("n\n"),
        lambda: (project / "build.log").write_text("ignored\n"),
        commit,
    )
    phone = await world.phone()
    listed = await _send(world, phone)

    assert listed["compared"] is True
    assert _seen(listed) == [
        ("base.txt", "modified"),
        ("committed.txt", "added"),
        ("dirty.txt", "modified"),
        ("gone.txt", "deleted"),
        ("שלום.txt", "added"),
    ]
    row = {"path": "base.txt", "change": "modified", "added_lines": 0, "deleted_lines": 0, "hidden": False}
    row = {**row, "note": "no_diff", "during_turn": True}
    assert listed["files"][0] == row
    read = await phone.ask("changes.diff", {"path": "base.txt"}, chat=bridge_tests.CHAT)
    assert (read["code"], read["body"]) == ("ok", {"file": row, "diff": "", "truncated": False})

    # A turn that changes nothing adds nothing, and a file that comes and goes over two turns is no change.
    world.script = _working((project / "committed.txt").unlink)
    listed = await _send(world, phone)
    assert "committed.txt" not in dict(_seen(listed))
    assert listed["compared"] is True

    # Only the phone of the owner gets it.
    _, detail = await bridge_tests.desk_answers(world.app, f"/agent/conversations/{bridge_tests.CHAT}", method="GET")
    assert agent_history.FOLDER_CHANGES_KEY in str([message.router_metadata for message in world.messages()])
    assert agent_history.FOLDER_CHANGES_KEY not in str([detail, world.calls])
    assert "committed.txt" not in str([detail, world.calls])


async def test_an_edit_tool_wins_over_the_comparison(built: None, world: bridge_tests.World) -> None:
    """Show a file one time, with its lines, when an edit tool of the chat reported it."""
    _repository(world.project)
    world.script = _working(lambda: (world.project / "base.txt").write_text("changed\n"))
    phone = await world.phone()
    await _send(world, phone)
    _store_reply(world, bridge_tests.CHAT, *_edits(_change("base.txt")))

    listed = (await phone.ask("changes.list", {}, chat=bridge_tests.CHAT))["body"]
    [file] = listed["files"]
    assert (file["path"], file["added_lines"], "during_turn" in file) == ("base.txt", 2, False)


async def test_a_private_file_of_a_command_has_no_name(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hide a private file, a link, and a file that the rules refuse only after the turn. Open none of them."""
    project = world.project
    _repository(project)
    outside = project.parent / "outside.txt"
    outside.write_text("outside")
    opened: list[str] = []
    real_open = git_actions.open_below

    def watched(root: Path, path: str) -> Any:
        """Note each file of the project that a look opens."""
        if root == project.resolve():
            opened.append(path)
        return real_open(root, path)

    monkeypatch.setattr(git_actions, "open_below", watched)
    world.script = _working(
        lambda: (project / ".env").write_text("KEY=1"),
        lambda: (project / "link.txt").symlink_to(outside),
        lambda: (project / "later.txt").write_text("x"),
    )
    phone = await world.phone()
    listed = await _send(world, phone)
    assert _seen(listed) == [("later.txt", "added")]
    assert [file["path"] for file in listed["files"] if file["hidden"]] == ["", ""]
    assert opened == ["later.txt"]

    is_private = changes_handler.is_private_file
    monkeypatch.setattr(
        changes_handler, "is_private_file", lambda folder, path: path == "later.txt" or is_private(folder, path)
    )
    listed = (await phone.ask("changes.list", {}, chat=bridge_tests.CHAT))["body"]
    assert [(file["path"], file["hidden"]) for file in listed["files"]] == [("", True)] * 3
    for path in (".env", "link.txt", "later.txt"):
        refused = await phone.ask("changes.diff", {"path": path}, chat=bridge_tests.CHAT)
        assert (path, refused["code"], refused["body"]) == (path, "not_allowed", {})


def test_a_file_that_was_private_at_the_turn_stays_hidden(folder: Path) -> None:
    """The rules can get looser later, but the file was private when the chat changed it.

    Args:
        folder: The chat's folder.
    """
    files = {"notes.txt": TurnFile("modified", hidden=True)}
    [row] = list_changes([], folder, files)["files"]
    assert (row["path"], row["hidden"]) == ("", True)
    with pytest.raises(ChangeRefusedError, match="not_allowed"):
        read_diff([], folder, "notes.txt", files)


async def test_a_chat_in_a_subfolder_has_only_its_own_files(built: None, world: bridge_tests.World) -> None:
    """Leave out what changed beside the folder of the chat, and name the files from that folder."""
    _repository(world.project)
    inside = world.project / "app"
    inside.mkdir()
    with Session(world.engine) as session, session.begin():
        chat = session.get(AgentConversationModel, bridge_tests.CHAT)
        assert chat is not None
        chat.repo_path = str(inside)
    world.script = _working(
        lambda: (inside / "a.txt").write_text("a"), lambda: (world.project / "beside.txt").write_text("b")
    )
    listed = await _send(world, await world.phone())
    assert (_seen(listed), len(listed["files"]), listed["compared"]) == ([("a.txt", "added")], 1, True)


async def test_two_turns_in_one_folder_both_show_the_file(built: None, world: bridge_tests.World) -> None:
    """Give both chats the mark that says that nobody knows the author."""
    _repository(world.project)
    with Session(world.engine) as session, session.begin():
        session.add(
            AgentConversationModel(
                id="second", username=bridge_tests.USER, repo_provider="local", repo_path=str(world.project)
            )
        )
    release = asyncio.Event()
    world.script = bridge_tests.holding(release)
    phone = await world.phone()
    chats = (bridge_tests.CHAT, "second")
    for chat in chats:
        sent = await phone.ask("chats.send", {"client_turn_id": chat, "text": "go"}, chat=chat)
        assert sent["code"] == "ok"
    await bridge_tests.until(lambda: len(world.calls) == 2)
    (world.project / "shared.txt").write_text("who")
    release.set()
    await bridge_tests.until(lambda: not live_turns.all_running())
    for chat in chats:
        listed = (await phone.ask("changes.list", {}, chat=chat))["body"]
        assert (_seen(listed), listed["compared"]) == ([("shared.txt", "added")], True)


@pytest.mark.parametrize("problem", ["no_repository", "no_commit", "too_many", "error_after", "old_turn"])
async def test_a_turn_that_cannot_be_compared_still_runs(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    """Run the turn as always, and say that the list is not complete."""
    if problem == "no_commit":
        _git(world.project, "init", "-q")
    elif problem != "no_repository":
        _repository(world.project)
    if problem == "too_many":
        monkeypatch.setattr(git_actions, "MAX_STATUS_FILES", 1)
    if problem == "old_turn":
        with Session(world.engine) as session, session.begin():
            session.add(
                AgentMessageModel(
                    conversation_id=bridge_tests.CHAT, role="user", content="old", created_at=datetime.now(UTC)
                )
            )
        _store_reply(world, bridge_tests.CHAT)

    def work() -> None:
        """Change two files, and break the repository in one case."""
        (world.project / "new.txt").write_text("n")
        (world.project / "new2.txt").write_text("n")
        if problem == "error_after":
            (world.project / ".git" / "HEAD").unlink()

    world.script = _working(work)
    listed = await _send(world, await world.phone())
    assert listed["compared"] is False
    assert len(_seen(listed)) == (2 if problem == "old_turn" else 0)
    assert world.messages()[-1].content == "ok"


@pytest.mark.parametrize("slow", ["first", "second"])
async def test_a_slow_disk_does_not_hold_a_turn(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    """Go on after the limit, keep the event loop free, and store nothing when the late look ends."""
    _repository(world.project)
    phone = await world.phone()
    release = threading.Event()
    looks: list[Path] = []
    real = git_actions.read_state

    def read(folder: Path) -> Any:
        """Wait in one of the looks until the test ends."""
        looks.append(folder)
        if len(looks) == (1 if slow == "first" else 2):
            release.wait(10)
        return real(folder)

    monkeypatch.setattr(git_actions, "read_state", read)

    def hurry() -> None:
        """Make the limit short."""
        monkeypatch.setattr(turns_module, "LOOK_SECONDS", 0.3)

    if slow == "first":
        hurry()
    # The first look of the other case has its full time, also on a busy computer.
    world.script = _working(hurry, lambda: (world.project / "new.txt").write_text("n"))
    try:
        listed = await asyncio.wait_for(_send(world, phone), 5)
    finally:
        release.set()
    assert (listed["compared"], listed["files"]) == (False, [])
    assert len(looks) == (1 if slow == "first" else 2)
    assert world.messages()[-1].content == "ok"


async def test_a_stop_during_the_first_look_ends_the_turn(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start no program after the stop, and let the chat take its next message."""
    _repository(world.project)
    phone = await world.phone()
    looking, release = threading.Event(), threading.Event()
    real = git_actions.read_state

    def read(folder: Path) -> Any:
        """Wait in the first look."""
        if not looking.is_set():
            looking.set()
            release.wait(10)
        return real(folder)

    monkeypatch.setattr(git_actions, "read_state", read)
    try:
        await phone.ask("chats.send", {"client_turn_id": "a", "text": "go"}, chat=bridge_tests.CHAT)
        await bridge_tests.until(looking.is_set)
        (turn,) = live_turns.running(bridge_tests.CHAT)
        turn.stop()
        await bridge_tests.until(lambda: not live_turns.running(bridge_tests.CHAT), 3)
        assert world.calls == []
    finally:
        release.set()
    sent = await phone.ask("chats.send", {"client_turn_id": "b", "text": "again"}, chat=bridge_tests.CHAT)
    assert sent["code"] == "ok"
    await bridge_tests.until(lambda: world.messages()[-1].content == "ok")


async def test_a_chat_that_no_phone_controls_is_not_compared(
    built: None, world: bridge_tests.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read no file of a chat outside the approved folders, and none while phone control is off."""
    looks: list[Path] = []
    monkeypatch.setattr(git_actions, "read_state", looks.append)
    await bridge_tests.until(lambda: world.bridge.connection == "online")
    await world.desk(bridge_tests.OUTSIDE, detach=True).task
    await bridge_tests.until(lambda: not live_turns.all_running())
    await world.change(enabled=False)
    await world.desk(detach=True).task
    await bridge_tests.until(lambda: len(world.messages()) == 2)
    assert (len(world.calls), looks) == (2, [])


def test_a_look_writes_nothing_to_the_repository(tmp_path: Path) -> None:
    """Leave each file of the Git folder as it is: no index refresh and no new object."""
    _repository(tmp_path, other="o\n")
    (tmp_path / "base.txt").write_text("changed\n")
    # The index has an old time for this file, so a plain ``git status`` writes the index.
    os.utime(tmp_path / "other.txt", (1, 1))

    def held() -> dict[str, tuple[int, bytes]]:
        """Read the Git folder."""
        files = (path for path in (tmp_path / ".git").rglob("*") if path.is_file())
        return {str(path): (path.stat().st_mtime_ns, path.read_bytes()) for path in files}

    before = held()
    state = git_actions.read_state(tmp_path)
    assert held() == before
    assert {path: file.change for path, file in state.files.items()} == {"base.txt": "modified"}
    # The id is the one that a commit gives.
    content = state.files["base.txt"].content
    assert content == f"100644 {_git(tmp_path, 'hash-object', 'base.txt').strip()}"


def _difference(folder: Path, *steps: Callable[[], Any]) -> dict[str, tuple[str, bool]]:
    """Compare a repository before and after some steps, as a turn does.

    Args:
        folder: The repository.
        *steps: What the turn does.

    Returns:
        The change of each file, and whether its name is hidden.
    """
    before = git_actions.read_state(folder)
    for step in steps:
        step()
    files = turn_changes._changed_files(before, git_actions.read_state(folder), folder.resolve())
    return {file["path"]: (file["change"], file["hidden"]) for file in files}


def _commit_all(folder: Path) -> None:
    """Commit each file that is not ignored."""
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "next")


def test_a_new_ignore_rule_deletes_no_file(tmp_path: Path) -> None:
    """Show only a real delete when a turn makes untracked files ignored."""
    _repository(tmp_path)
    for name in ("same", "edited", "gone"):
        (tmp_path / f"{name}.tmp").write_text("old\n")
    found = _difference(
        tmp_path,
        lambda: (tmp_path / ".gitignore").write_text("*.tmp\n"),
        lambda: (tmp_path / "edited.tmp").write_text("new\n"),
        (tmp_path / "gone.tmp").unlink,
    )
    assert found == {
        ".gitignore": ("modified", False),
        "edited.tmp": ("modified", False),
        "gone.tmp": ("deleted", False),
    }


@pytest.mark.parametrize("ignore", [False, True])
@pytest.mark.parametrize("commit", [False, True])
def test_a_file_out_of_the_index_is_still_there(tmp_path: Path, ignore: bool, commit: bool) -> None:
    """Show no change for ``git rm --cached``, but show an edit or a delete that comes with it."""
    _repository(tmp_path, same="s\n", edited="e\n", gone="g\n")
    (tmp_path / "link").symlink_to("base.txt")
    _commit_all(tmp_path)

    def turn() -> None:
        """Take the files out of the index, and change two of them."""
        _git(tmp_path, "rm", "-q", "--cached", "same.txt", "edited.txt", "gone.txt", "link")
        (tmp_path / "edited.txt").write_text("new\n")
        (tmp_path / "gone.txt").unlink()
        if ignore:
            (tmp_path / ".git" / "info" / "exclude").write_text("same.txt\nedited.txt\ngone.txt\nlink\n")
        if commit:
            _git(tmp_path, "commit", "-qm", "next")

    assert _difference(tmp_path, turn) == {"edited.txt": ("modified", False), "gone.txt": ("deleted", False)}


@pytest.mark.parametrize("commit", [False, True])
def test_a_removed_ignore_rule_adds_no_file(tmp_path: Path, commit: bool) -> None:
    """Show only the file that the turn made, not the old files that became visible."""
    _repository(tmp_path)
    (tmp_path / "old.log").write_text("old\n")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "old.txt").write_text("old\n")
    (tmp_path / ".gitignore").write_text("*.log\nout/\n")
    _commit_all(tmp_path)
    found = _difference(
        tmp_path,
        lambda: (tmp_path / ".gitignore").write_text("\n"),
        lambda: (tmp_path / "new.log").write_text("new\n"),
        lambda: _commit_all(tmp_path) if commit else None,
    )
    assert found == {".gitignore": ("modified", False), "new.log": ("added", False)}


def test_a_commit_with_other_line_ends_changes_no_file(tmp_path: Path) -> None:
    """Compare the bytes on disk, because the commit of a CRLF file holds other bytes."""
    _repository(tmp_path, dirty="d\n", clean="c\n", edited="e\n")
    _git(tmp_path, "config", "core.autocrlf", "true")
    (tmp_path / "dirty.txt").write_bytes(b"mine\r\n")
    (tmp_path / "new.txt").write_bytes(b"new\r\n")
    (tmp_path / "clean.txt").write_bytes(b"c\r\n")
    found = _difference(
        tmp_path,
        lambda: (tmp_path / "edited.txt").write_bytes(b"more\r\n"),
        lambda: _commit_all(tmp_path),
        lambda: _git(tmp_path, "rm", "-q", "--cached", "clean.txt"),
    )
    assert found == {"edited.txt": ("modified", False)}


def test_a_commit_of_new_line_ends_is_a_change(tmp_path: Path) -> None:
    """Show a file whose line ends the turn changed on disk, with and without a commit."""
    _repository(tmp_path, one="1\n", two="2\n")
    found = _difference(
        tmp_path,
        lambda: (tmp_path / "one.txt").write_bytes(b"1\r\n"),
        lambda: _commit_all(tmp_path),
        lambda: (tmp_path / "two.txt").write_bytes(b"2\r\n"),
    )
    assert found == {"one.txt": ("modified", False), "two.txt": ("modified", False)}


def test_a_commit_of_unopened_files_changes_none(tmp_path: Path) -> None:
    """Show no row for a link and a private file that only got committed, and still show a real change."""
    _repository(tmp_path)
    (tmp_path / ".env.old").write_text("KEY=1")
    _commit_all(tmp_path)
    (tmp_path / "link").symlink_to("base.txt")
    (tmp_path / ".env").write_text("KEY=1")
    found = _difference(
        tmp_path,
        lambda: (tmp_path / ".env.old").write_text("KEY=2"),
        lambda: (tmp_path / "new").symlink_to("base.txt"),
        lambda: _commit_all(tmp_path),
    )
    assert found == {".env.old": ("modified", True), "new": ("added", True)}


def test_a_commit_of_a_large_file_pointer_changes_no_file(tmp_path: Path) -> None:
    """Know a Git LFS file by its content, also where the commit holds only the pointer."""
    _repository(tmp_path)
    content = b"large\n"
    pointer = (
        f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(content).hexdigest()}\n"
        f"size {len(content)}\n"
    )
    (tmp_path / "pointer").write_text(pointer)
    _git(tmp_path, "config", "filter.lfs.clean", f"cat '{tmp_path / 'pointer'}'")
    (tmp_path / ".gitattributes").write_text("*.bin filter=lfs\n")
    (tmp_path / "old.bin").write_bytes(content)
    _commit_all(tmp_path)
    assert _git(tmp_path, "show", "HEAD:old.bin") == pointer
    (tmp_path / "new.bin").write_bytes(content)
    found = _difference(
        tmp_path, lambda: _commit_all(tmp_path), lambda: _git(tmp_path, "rm", "-q", "--cached", "old.bin")
    )
    assert found == {}


def test_a_folder_that_became_a_link_does_not_keep_its_files(tmp_path: Path) -> None:
    """Look for a deleted file without a step through a link."""
    _repository(tmp_path)
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file.txt").write_text("same\n")
    _commit_all(tmp_path)
    found = _difference(
        tmp_path,
        lambda: (tmp_path / "one").rename(tmp_path / "moved.log"),
        lambda: (tmp_path / "one").symlink_to("two"),
    )
    assert found["one/file.txt"][0] == "deleted"


def test_a_submodule_out_of_the_index_is_no_change(tmp_path: Path) -> None:
    """Show no row for a nested repository that only left the index or came into it."""
    _repository(tmp_path)
    (tmp_path / "sub").mkdir()
    _repository(tmp_path / "sub")
    assert _difference(tmp_path, lambda: _commit_all(tmp_path)) == {}
    assert _difference(tmp_path, lambda: _git(tmp_path, "rm", "-q", "--cached", "sub")) == {}


def _fork(folder: Path, theirs: dict[str, str | None], ours: dict[str, str | None]) -> None:
    """Commit different content on ``other`` and on ``main``, and stay on ``main``.

    Args:
        folder: The repository.
        theirs: The content of each file on ``other``; ``None`` deletes it.
        ours: The same for ``main``.
    """
    _git(folder, "branch", "other")
    for branch, files in (("other", theirs), ("main", ours)):
        _git(folder, "switch", "-q", branch)
        for name, text in files.items():
            (folder / name).unlink(missing_ok=True)
            if text is not None:
                (folder / name).write_text(text)
        _commit_all(folder)


def _conflict(folder: Path, *command: str) -> None:
    """Run a Git command that stops at a conflict."""
    with pytest.raises(subprocess.CalledProcessError):
        _git(folder, *command)
    assert "\nu " in f"\n{_git(folder, 'status', '--porcelain=v2')}"


@pytest.mark.parametrize("command", [("merge", "other"), ("cherry-pick", "other"), ("rebase", "other")])
def test_a_conflict_is_an_edit_and_hides_no_delete(tmp_path: Path, command: tuple[str, ...]) -> None:
    """Compare a file in a conflict with its content before the turn."""
    _repository(tmp_path, edited="old\n", gone="old\n")
    _fork(tmp_path, {"edited.txt": "theirs\n", "gone.txt": "theirs\n"}, {"edited.txt": "ours\n", "gone.txt": "ours\n"})
    found = _difference(tmp_path, lambda: _conflict(tmp_path, *command), (tmp_path / "gone.txt").unlink)
    assert found == {"edited.txt": ("modified", False), "gone.txt": ("deleted", False)}


def test_a_conflict_of_a_stash_is_an_edit(tmp_path: Path) -> None:
    """Compare a file in a conflict of ``git stash pop`` with its content before the turn."""
    _repository(tmp_path, edited="old\n", gone="old\n")
    for text in ("theirs\n", "ours\n"):
        for name in ("edited.txt", "gone.txt"):
            (tmp_path / name).write_text(text)
        if text == "theirs\n":
            _git(tmp_path, "stash", "-q")
    _commit_all(tmp_path)
    found = _difference(tmp_path, lambda: _conflict(tmp_path, "stash", "pop"), (tmp_path / "gone.txt").unlink)
    assert found == {"edited.txt": ("modified", False), "gone.txt": ("deleted", False)}


def test_a_conflict_with_one_side_tells_what_is_on_disk(tmp_path: Path) -> None:
    """Add only a file that was not there, and give no row to one that Git left as it was."""
    _repository(tmp_path, ours="old\n", theirs="old\n")
    _git(tmp_path, "config", "core.autocrlf", "true")
    _fork(tmp_path, {"ours.txt": None, "theirs.txt": "new\n"}, {"ours.txt": "new\r\n", "theirs.txt": None})
    assert _difference(tmp_path, lambda: _conflict(tmp_path, "merge", "other")) == {"theirs.txt": ("added", False)}


def test_a_conflict_at_a_new_name_adds_the_file(tmp_path: Path) -> None:
    """Do not take the content that Git moved from the old name for an older file."""
    lines = [f"{number}\n" for number in range(9)]
    _repository(tmp_path, old="".join(lines))
    _git(tmp_path, "branch", "other")
    (tmp_path / "old.txt").write_text("".join(["ours\n", *lines[1:]]))
    _commit_all(tmp_path)
    _git(tmp_path, "switch", "-q", "other")
    _git(tmp_path, "mv", "old.txt", "new.txt")
    (tmp_path / "new.txt").write_text("".join(["theirs\n", *lines[1:]]))
    _commit_all(tmp_path)
    _git(tmp_path, "switch", "-q", "main")
    found = _difference(tmp_path, lambda: _conflict(tmp_path, "merge", "other"))
    assert found == {"old.txt": ("deleted", False), "new.txt": ("added", False)}


def test_a_conflict_that_makes_a_link_is_an_edit(tmp_path: Path) -> None:
    """Show a file that a conflict replaced with a link."""
    _repository(tmp_path, file="old\n")
    _fork(tmp_path, {"base.txt": "other\n"}, {"file.txt": "ours\n"})
    _git(tmp_path, "switch", "-q", "other")
    (tmp_path / "file.txt").unlink()
    (tmp_path / "file.txt").symlink_to("base.txt")
    _commit_all(tmp_path)
    _git(tmp_path, "switch", "-q", "main")
    found = _difference(tmp_path, lambda: _conflict(tmp_path, "merge", "other"))
    assert found["file.txt"] == ("modified", True)


def test_a_conflict_from_before_the_turn_shows_only_its_solution(tmp_path: Path) -> None:
    """Compare a file that was already in a conflict with the content that it had there."""
    _repository(tmp_path, solved="old\n", same="old\n")
    _fork(tmp_path, {"solved.txt": "theirs\n", "same.txt": "theirs\n"}, {"solved.txt": "ours\n", "same.txt": "ours\n"})
    _conflict(tmp_path, "merge", "other")
    found = _difference(tmp_path, lambda: (tmp_path / "solved.txt").write_text("both\n"), lambda: _commit_all(tmp_path))
    assert found == {"solved.txt": ("modified", False)}


@pytest.mark.parametrize("options", [(), ("--sparse-index",)])
def test_a_file_out_of_a_sparse_checkout_is_no_change(tmp_path: Path, options: tuple[str, ...]) -> None:
    """Show only what a pull changes on disk, and also a file that comes on disk."""
    _repository(tmp_path)
    for name in ("in", "out"):
        (tmp_path / name).mkdir()
        for file in ("edited", "gone"):
            (tmp_path / name / file).write_text("old\n")
    _commit_all(tmp_path)
    _git(tmp_path, "switch", "-qc", "other")
    for name in ("in", "out"):
        (tmp_path / name / "edited").write_text("new\n")
        (tmp_path / name / "gone").unlink()
        (tmp_path / name / "new").write_text("new\n")
    _commit_all(tmp_path)
    _git(tmp_path, "switch", "-q", "main")
    _git(tmp_path, "sparse-checkout", "set", *options, "in")
    inside = {"in/edited": ("modified", False), "in/gone": ("deleted", False), "in/new": ("added", False)}
    assert _difference(tmp_path, lambda: _git(tmp_path, "merge", "-q", "--ff-only", "other")) == inside
    _git(tmp_path, "reset", "-q", "--hard", "HEAD~1")
    found = _difference(
        tmp_path,
        lambda: _git(tmp_path, "sparse-checkout", "disable"),
        lambda: _git(tmp_path, "merge", "-q", "--ff-only", "other"),
    )
    assert found == {**inside, "out/edited": ("added", False), "out/new": ("added", False)}


def test_a_file_that_was_only_announced_is_not_deleted(tmp_path: Path) -> None:
    """Give no row to a file that came with ``git add -N`` and went in the same turn."""
    _repository(tmp_path)
    found = _difference(
        tmp_path,
        lambda: (tmp_path / "new.txt").write_text("new\n"),
        lambda: _git(tmp_path, "add", "-N", "new.txt"),
        (tmp_path / "new.txt").unlink,
    )
    assert found == {}


# A phone may not open these names, and they are only names on macOS and Linux.
_ODD_NAMES = ("aux.c", "Shot 1:2.png", "last.", "last ", "~first", "a\tb", "a\nb")


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such names")
@pytest.mark.parametrize("tracked", [False, True])
@pytest.mark.parametrize("name", _ODD_NAMES)
def test_a_name_that_a_phone_cannot_open_is_compared_by_content(tmp_path: Path, name: str, tracked: bool) -> None:
    """Give no row for the same bytes with a new time, and a row for other bytes with the same time."""
    _repository(tmp_path)
    file = tmp_path / name
    if tracked:
        file.write_text("old\n")
        _commit_all(tmp_path)
    file.write_text("one\n")
    os.utime(file, (1, 1))
    steps = (lambda: _git(tmp_path, "stash", "-qu"), lambda: _git(tmp_path, "stash", "pop", "-q"))
    assert _difference(tmp_path, *steps) == {}
    assert _difference(tmp_path, lambda: os.utime(file, (2, 2))) == {}
    assert _difference(tmp_path, lambda: _commit_all(tmp_path)) == {}
    file.write_text("one more\n")
    os.utime(file, (2, 2))
    changed = _difference(tmp_path, lambda: file.write_text("two more\n"), lambda: os.utime(file, (2, 2)))
    assert changed == {name: ("modified", False)}


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such names")
def test_an_odd_name_opens_no_link_and_no_private_file(tmp_path: Path) -> None:
    """Hold only the reason for a link and a private file, whatever their names are."""
    _repository(tmp_path)
    (tmp_path / "aux.c").symlink_to("base.txt")
    (tmp_path / ".env.a:b").write_text("KEY=1")
    files = git_actions.read_state(tmp_path).files
    assert {path: (file.content, file.forms) for path, file in files.items()} == {
        "aux.c": ("link", ()),
        ".env.a:b": ("private", ()),
    }


def test_a_file_in_the_place_of_a_link_is_compared_by_content(tmp_path: Path) -> None:
    """Read a file that is a link in the commit and a regular file on disk."""
    _repository(tmp_path)
    (tmp_path / "link").symlink_to("base.txt")
    _commit_all(tmp_path)
    (tmp_path / "link").unlink()
    (tmp_path / "link").write_text("one\n")
    assert _difference(tmp_path, lambda: os.utime(tmp_path / "link", (1, 1))) == {}
    changed = _difference(
        tmp_path, lambda: (tmp_path / "link").write_text("two\n"), lambda: os.utime(tmp_path / "link", (1, 1))
    )
    assert changed == {"link": ("modified", False)}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="Needs a file that this user cannot read")
@pytest.mark.parametrize("tracked", [False, True])
def test_an_unreadable_file_is_compared_only_when_nothing_touched_it(tmp_path: Path, tracked: bool) -> None:
    """Do not guess: the same times are the same file, and other times stop the comparison."""
    _repository(tmp_path)
    file = tmp_path / "locked.txt"
    if tracked:
        file.write_text("old\n")
        _commit_all(tmp_path)

    def write(text: str) -> None:
        """Write the file as its owner can, and set back its time."""
        file.touch()
        file.chmod(0o600)
        file.write_text(text)
        os.utime(file, (1, 1))
        file.chmod(0)

    if tracked:
        with pytest.raises(git_actions.GitActionError):
            _difference(tmp_path, lambda: file.chmod(0))
    write("one\n")
    found = _difference(tmp_path, lambda: (tmp_path / "base.txt").write_text("new\n"))
    assert found == {"base.txt": ("modified", False)}
    for step in (lambda: write("two\n"), lambda: os.utime(file, (2, 2)), lambda: file.chmod(0o600)):
        with pytest.raises(git_actions.GitActionError) as refused:
            _difference(tmp_path, step)
        assert refused.value.code == "file_refused"
    file.chmod(0)
    assert _difference(tmp_path, file.unlink) == {"locked.txt": ("deleted", False)}
    assert _difference(tmp_path, lambda: write("new\n")) == {"locked.txt": ("added", False)}


def _ignores_case(folder: Path) -> bool:
    """Tell whether the disk opens a file also by a name in other letter case."""
    (folder / "case.probe").touch()
    found = (folder / "CASE.PROBE").exists()
    (folder / "case.probe").unlink()
    return found


@pytest.mark.parametrize("state", ["committed", "staged", "untracked"])
@pytest.mark.parametrize("names", [("Readme.md", "README.md"), ("dir/a.txt", "Dir/a.txt")])
def test_a_rename_of_only_letter_case_deletes_the_old_name(
    tmp_path: Path, state: str, names: tuple[str, str]
) -> None:
    """Show both names, also when the disk finds the new file by the old name."""
    old, new = names
    _repository(tmp_path)
    (tmp_path / old).parent.mkdir(exist_ok=True)
    (tmp_path / old).write_text("old\n")
    parts = old.split("/")[0], new.split("/")[0]
    # Git refuses to rename a folder directly to its own name in other letter case.
    steps: list[Callable[[], Any]] = [
        lambda: _git(tmp_path, "mv", parts[0], "between"),
        lambda: _git(tmp_path, "mv", "between", parts[1]),
    ]
    if state == "untracked":
        steps = [lambda: (tmp_path / parts[0]).rename(tmp_path / parts[1])]
    else:
        _commit_all(tmp_path)
    if state == "committed":
        steps.append(lambda: _git(tmp_path, "commit", "-qm", "rename"))
    assert _difference(tmp_path, *steps) == {old: ("deleted", False), new: ("added", False)}
    if state != "untracked":
        assert _difference(tmp_path, lambda: _git(tmp_path, "rm", "-qf", new)) == {new: ("deleted", False)}


def test_a_name_that_git_still_knows_is_not_deleted(tmp_path: Path) -> None:
    """Follow Git: a rename of only letter case that the index does not have is no change."""
    if not _ignores_case(tmp_path):
        pytest.skip("Needs a disk that ignores letter case")
    _repository(tmp_path)
    (tmp_path / "dir").mkdir()
    for name in ("Readme.md", "dir/a.txt"):
        (tmp_path / name).write_text("old\n")
    _commit_all(tmp_path)
    for name in ("Readme.md", "dir/a.txt"):
        (tmp_path / name).write_text("new\n")
    assert _difference(
        tmp_path,
        lambda: (tmp_path / "Readme.md").rename(tmp_path / "README.md"),
        lambda: (tmp_path / "dir").rename(tmp_path / "Dir"),
    ) == {}
    assert _difference(tmp_path, lambda: (tmp_path / "Dir" / "b.txt").write_text("b\n")) == {
        "Dir/b.txt": ("added", False)
    }


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_the_unicode_form_of_a_name_is_no_rename(tmp_path: Path, form: Literal["NFC", "NFD"]) -> None:
    """Compare a file whose name the disk and Git can write in two ways."""
    _repository(tmp_path)
    file = tmp_path / unicodedata.normalize(form, "caf\u00e9.txt")
    file.write_text("old\n")
    found = _difference(tmp_path, lambda: file.write_text("new\n"))
    assert [change for change, _ in found.values()] == ["modified"]


def test_a_look_ends_at_its_moment(tmp_path: Path) -> None:
    """Start no Git command after the end, however many a look needs."""
    _repository(tmp_path)
    with git_actions.finished_by(time.monotonic() - 1), pytest.raises(git_actions.GitActionError) as refused:
        git_actions.read_state(tmp_path)
    assert refused.value.code == "timed_out"
