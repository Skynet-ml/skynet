"""The CLIs' own file restores for a rewind, with fake CLIs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local.chat_providers import claude, file_rewind, opencode
from core.local.chat_providers.file_rewind import FileRestoreError, RewindPoint, can_restore_files, restore_files
from core.local.chat_providers.opencode import OpenCodeError

_FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, pathlib, sys
pathlib.Path(os.environ["FAKE_LOG"]).write_text(json.dumps(
    [sys.argv[1:], os.getcwd(), os.environ.get("CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING")]))
sys.exit(int(os.environ["FAKE_EXIT"]))
"""


def _claude_chat(tmp_path: Path) -> RewindPoint:
    """Store a Claude Code session of two turns; the second turn changed a.txt and made b.txt.

    Args:
        tmp_path: Holds the user's folder and Claude Code's folder.

    Returns:
        A rewind of the second turn.
    """
    work, config = tmp_path / "work", tmp_path / "claude"
    work.mkdir()
    (work / "a.txt").write_text("new", encoding="utf-8")
    (work / "b.txt").write_text("made", encoding="utf-8")
    backups = config / "file-history" / "s-1"
    backups.mkdir(parents=True)
    (backups / "a@v1").write_text("old", encoding="utf-8")

    def snapshot(message: str, files: dict[str, Any]) -> dict[str, Any]:
        """Build a checkpoint row.

        Args:
            message: The checkpoint's message.
            files: The backup's file name of each path.

        Returns:
            The transcript row.
        """
        tracked = {path: {"backupFileName": name, "version": 1} for path, name in files.items()}
        return {
            "type": "file-history-snapshot",
            "messageId": message,
            "snapshot": {"messageId": message, "trackedFileBackups": tracked},
        }

    rows = [
        snapshot("u1", {}),
        {"type": "user", "uuid": "u1", "parentUuid": None, "message": {"content": "one"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "message": {"content": []}},
        snapshot("u2", {"a.txt": "a@v1"}),
        {"type": "user", "uuid": "u2", "parentUuid": "a1", "message": {"content": "two"}},
        {
            "type": "file-history-delta",
            "messageId": "a2",
            "snapshotMessageId": "u2",
            "trackingPath": "b.txt",
            "backup": {"backupFileName": None, "version": 1},
        },
        {"type": "assistant", "uuid": "a2", "parentUuid": "u2", "message": {"content": []}},
    ]
    project = config / "projects" / claude.project_folder_name(work)
    project.mkdir(parents=True)
    (project / "s-1.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return RewindPoint("claude-code", "s-1", work, {"CLAUDE_CONFIG_DIR": str(config)}, 1)


def test_claude_has_files_only_when_a_checkpoint_differs(tmp_path: Path) -> None:
    """The option goes away once every file is as it was before the message.

    Args:
        tmp_path: Holds the session.
    """
    point = _claude_chat(tmp_path)
    assert can_restore_files(point)
    (point.cwd / "a.txt").write_text("old", encoding="utf-8")
    assert can_restore_files(point)
    (point.cwd / "b.txt").unlink()
    assert not can_restore_files(point)


def test_claude_has_no_files_without_checkpoints(tmp_path: Path) -> None:
    """A turn from before the checkpoint switch has no snapshot, and a longer count has no message.

    Args:
        tmp_path: Holds the session.
    """
    point = _claude_chat(tmp_path)
    assert not can_restore_files(RewindPoint(point.provider_id, point.session_id, point.cwd, point.env, 3))
    path = next(tmp_path.glob("claude/projects/*/s-1.jsonl"))
    lines = [line for line in path.read_text().splitlines(True) if "file-history" not in line]
    path.write_text("".join(lines), encoding="utf-8")
    assert not can_restore_files(point)


@pytest.mark.parametrize("code", [0, 1], ids=["restores", "fails"])
async def test_claude_runs_its_own_file_rewind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int) -> None:
    """The command names the session and the removed message, and its failure is an error.

    Args:
        monkeypatch: Installs the fake CLI.
        tmp_path: Holds the session and the fake CLI.
        code: The fake CLI's exit code.
    """
    binary, log = tmp_path / "claude-cli", tmp_path / "log.json"
    binary.write_text(_FAKE_CLAUDE, encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(file_rewind, "find_claude", lambda: str(binary))
    point = _claude_chat(tmp_path)
    point.env.update(FAKE_LOG=str(log), FAKE_EXIT=str(code))
    if code:
        with pytest.raises(FileRestoreError):
            await restore_files(point)
    else:
        await restore_files(point)
    argv, cwd, switch = json.loads(log.read_text())
    assert argv == ["-p", "--resume", "s-1", "--rewind-files", "u2"]
    assert (cwd, switch) == (str(point.cwd), "true")


async def test_codex_has_no_file_restore(tmp_path: Path) -> None:
    """Codex rolls back only the conversation.

    Args:
        tmp_path: The chat's folder.
    """
    point = RewindPoint("codex-cli", "s-1", tmp_path, {}, 1)
    assert not can_restore_files(point)
    with pytest.raises(FileRestoreError):
        await restore_files(point)


def _opencode_chat(tmp_path: Path, v2: bool) -> RewindPoint:
    """Store an OpenCode session of three turns; only the second changed a file.

    Args:
        tmp_path: Holds OpenCode's data folder.
        v2: Whether OpenCode 2 wrote the database.

    Returns:
        A rewind of the last turn.
    """
    data = tmp_path / "opencode"
    data.mkdir()
    connection = sqlite3.connect(data / "opencode.db")
    if v2:
        connection.execute("CREATE TABLE session_message (id, session_id, type, seq, data)")
        for turn in range(3):
            done = {"snapshot": {"files": ["a.txt"]}} if turn == 1 else {}
            connection.execute("INSERT INTO session_message VALUES (?, 's-1', 'user', ?, '{}')", (f"u{turn}", turn * 2))
            connection.execute(
                "INSERT INTO session_message VALUES (?, 's-1', 'assistant', ?, ?)",
                (f"a{turn}", turn * 2 + 1, json.dumps(done)),
            )
    else:
        connection.execute("CREATE TABLE message (id, session_id, data)")
        connection.execute("CREATE TABLE part (id, message_id, session_id, data)")
        for turn in range(3):
            for name, role in ((f"m{turn}0", "user"), (f"m{turn}1", "assistant")):
                part = {"type": "patch", "files": ["a.txt"]} if (turn, role) == (1, "assistant") else {"type": "text"}
                connection.execute("INSERT INTO message VALUES (?, 's-1', ?)", (name, json.dumps({"role": role})))
                connection.execute("INSERT INTO part VALUES (?, ?, 's-1', ?)", ("p" + name, name, json.dumps(part)))
    connection.commit()
    connection.close()
    return RewindPoint("opencode", "s-1", tmp_path, {"XDG_DATA_HOME": str(tmp_path)}, 1)


@pytest.mark.parametrize("v2", [False, True], ids=["v1", "v2"])
def test_opencode_has_files_only_when_a_removed_turn_changed_one(tmp_path: Path, v2: bool) -> None:
    """Only the removed turns count, and a session with fewer turns has no place to go back to.

    Args:
        tmp_path: Holds the database.
        v2: Whether OpenCode 2 wrote the database.
    """
    point = _opencode_chat(tmp_path, v2)
    found = [can_restore_files(RewindPoint("opencode", "s-1", tmp_path, point.env, n)) for n in (1, 2, 3, 4)]
    assert found == [False, True, True, False]


class _FakeSession:
    """An OpenCode server that records its calls."""

    calls: list[tuple[str, str, Any]] = []
    v2 = False
    fails = False

    def __init__(self) -> None:
        """Start with no server."""
        self._v2 = self if self.v2 else None

    async def _start(self, _cwd: Path, _env: dict[str, str]) -> None:
        """Start nothing.

        Args:
            _cwd: Unused.
            _env: Unused.
        """

    async def _boundary(self, _session_id: str, dropped: int) -> str:
        """Name the message of a turn.

        Args:
            _session_id: Unused.
            dropped: The dropped turns.

        Returns:
            The message id.
        """
        return f"boundary-{dropped}"

    async def _call(self, method: str, path: str, body: Any = None) -> Any:
        """Record a request.

        Args:
            method: The HTTP method.
            path: The path.
            body: The JSON body.

        Returns:
            The session's messages, for a list.

        Raises:
            OpenCodeError: When the server refuses the revert.
        """
        self.calls.append((method, path, body))
        if method == "GET":
            return [
                {"info": {"id": f"m{n}", "role": role}, "parts": [{"type": "text", "text": "x"}]}
                for n, role in enumerate(["user", "assistant", "user", "assistant"])
            ]
        if self.fails:
            raise OpenCodeError("refused")
        return None

    async def close(self) -> None:
        """Record the end."""
        self.calls.append(("close", "", None))


@pytest.mark.parametrize("fails", [False, True], ids=["restores", "fails"])
@pytest.mark.parametrize(
    ("v2", "request_"),
    [
        (False, ("POST", "/session/s-1/revert", {"messageID": "m2"})),
        (True, ("POST", "/api/session/s-1/revert/stage", {"messageID": "boundary-1", "files": True})),
    ],
    ids=["v1", "v2"],
)
async def test_opencode_reverts_its_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, v2: bool, request_: tuple[str, str, Any], fails: bool
) -> None:
    """The server's own revert restores the files, and the server always stops.

    Args:
        monkeypatch: Installs the fake server.
        tmp_path: The chat's folder.
        v2: Whether the server is OpenCode 2.
        request_: The revert that the server must get.
        fails: Whether the server refuses it.
    """
    fake = type("Fake", (_FakeSession,), {"calls": [], "v2": v2, "fails": fails})
    monkeypatch.setattr(opencode, "OpenCodeSession", fake)
    point = RewindPoint("opencode", "s-1", tmp_path, {}, 1)
    if fails:
        with pytest.raises(FileRestoreError):
            await restore_files(point)
    else:
        await restore_files(point)
    assert fake.calls[-2:] == [request_, ("close", "", None)]
