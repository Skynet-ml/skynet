"""Tests for the reader of the sessions that the user's own CLIs keep for a folder."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

import pyarrow as pa
import pytest

from .. import session_import
from ..chat_providers.acp import AcpChatProvider, AcpProviderFactory, AcpSession
from ..chat_providers.claude import project_folder_name
from ..cli_accounts import FIRST, CliAccount
from ..session_import import CliSession, list_acp_sessions, list_sessions

_ID = "11111111-1111-4111-8111-111111111111"
_OTHER_ID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a project folder, with one account per CLI.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Returns:
        The resolved folder.
    """
    monkeypatch.setattr(session_import, "accounts", lambda provider: [CliAccount(FIRST, provider, "", default=True)])
    path = tmp_path / "my.project"
    path.mkdir()
    return path.resolve()


def _write(path: Path, *records: dict[str, Any] | str, changed: int = 1_700_000_000) -> Path:
    """Write a transcript.

    Args:
        path: The file.
        records: The records, or raw lines.
        changed: The file's change time in seconds.

    Returns:
        The file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{each if isinstance(each, str) else json.dumps(each)}\n" for each in records))
    os.utime(path, (changed, changed))
    return path


def _claude(home: Path, folder: Path, session_id: str, *records: dict[str, Any] | str, changed: int = 1) -> Path:
    """Write a Claude Code transcript for a folder.

    Args:
        home: The home folder.
        folder: The project folder.
        session_id: The session's id.
        records: The records.
        changed: The file's change time in seconds.

    Returns:
        The file.
    """
    path = home / ".claude/projects" / project_folder_name(folder) / f"{session_id}.jsonl"
    return _write(path, *records, changed=changed)


def _said(role: str, content: object, cwd: Path | None = None, **more: Any) -> dict[str, Any]:
    """Build a Claude Code message record.

    Args:
        role: ``user`` or ``assistant``.
        content: The message's content.
        cwd: The record's folder.
        more: More fields of the record.

    Returns:
        The record.
    """
    message = {"role": role, "content": content, **({"model": "claude-x"} if role == "assistant" else {})}
    record = {"type": role, "message": message, "timestamp": "2026-01-02T03:04:05Z", **more}
    return record | ({"cwd": str(cwd)} if cwd else {})


def _list(home: Path, folder: Path, taken: set[tuple[str, str]] | None = None, **more: Any) -> list[CliSession]:
    """List a folder's sessions under a test home.

    Args:
        home: The home folder.
        folder: The project folder.
        taken: The sessions that Skynet has.
        more: More arguments of ``list_sessions``.

    Returns:
        The sessions.
    """
    return list_sessions(folder, taken or set(), env={}, home=home, **more)


def test_claude_shows_what_the_user_and_the_model_wrote(tmp_path: Path, folder: Path) -> None:
    """Hidden records, tool calls, command output and bad lines give no message, and answer parts join."""
    _claude(
        tmp_path,
        folder,
        _ID,
        "{not json",
        _said("user", "<command-name>/clear</command-name><command-args></command-args>", folder),
        _said("user", "<local-command-stdout>done</local-command-stdout>"),
        _said("user", "hidden", isMeta=True),
        _said("user", "<system-reminder>x</system-reminder>\nFix the login\nmore"),
        _said("assistant", [{"type": "thinking", "text": "secret"}, {"type": "text", "text": "Looking."}]),
        _said("user", [{"type": "tool_result", "content": "file"}]),
        _said("assistant", [{"type": "tool_use", "name": "Read"}]),
        _said("assistant", [{"type": "text", "text": "Fixed.\x00\ud83d"}]),
        _said("assistant", "from a subagent", isSidechain=True),
        {
            "type": "attachment",
            "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "And test it"},
        },
    )

    [session] = _list(tmp_path, folder)

    assert [(each.role, each.text) for each in session.messages] == [
        ("user", "/clear"),
        ("user", "<system-reminder>x</system-reminder>\nFix the login\nmore"),
        ("assistant", "Looking.\n\nFixed."),
        ("user", "And test it"),
    ]
    times = [each.at for each in session.messages]
    assert times == sorted(set(times))
    assert (session.id, session.resume_id, session.title) == (_ID, _ID, "Fix the login")
    assert (session.model, session.message_count) == ("claude-x", 4)


def test_claude_title_prefers_the_users_name(tmp_path: Path, folder: Path) -> None:
    """The user's rename wins over the automatic title, also when the automatic one comes later."""
    _claude(
        tmp_path,
        folder,
        _ID,
        _said("user", "hello", folder),
        {"type": "custom-title", "customTitle": "My name"},
        {"type": "ai-title", "aiTitle": "Automatic"},
    )

    assert [each.title for each in _list(tmp_path, folder)] == ["My name"]


def test_claude_leaves_out_empty_failed_and_foreign_sessions(tmp_path: Path, folder: Path) -> None:
    """A bare command, an error answer, another folder with the same CLI name and a bad file name do not show."""
    failed = _said("assistant", "Invalid API key")
    failed["message"]["model"] = "<synthetic>"
    _claude(tmp_path, folder, _ID, _said("user", "<command-name>/clear</command-name>", folder))
    _claude(tmp_path, folder, _OTHER_ID, _said("user", "hi", folder), failed)
    twin = folder.with_name("my-project")
    _claude(tmp_path, folder, "33333333-3333-4333-8333-333333333333", _said("user", "hi", twin))
    _claude(tmp_path, folder, "notes", _said("user", "hi", folder))

    assert _list(tmp_path, folder) == []


def _codex(folder: Path, session_id: str, **meta: Any) -> dict[str, Any]:
    """Build a Codex header record.

    Args:
        folder: The project folder.
        session_id: The thread's id.
        meta: More fields of the header.

    Returns:
        The record.
    """
    return {"type": "session_meta", "payload": {"id": session_id, "cwd": str(folder), **meta}}


def _item(role: str, text: str) -> dict[str, Any]:
    """Build a Codex message record.

    Args:
        role: ``user`` or ``assistant``.
        text: The text.

    Returns:
        The record.
    """
    kind = "input_text" if role == "user" else "output_text"
    return {
        "type": "response_item",
        "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]},
    }


def test_codex_counts_each_request_once_and_drops_its_context(tmp_path: Path, folder: Path) -> None:
    """The event of a request replaces the model's input; an input with no event stays without the context."""
    context = "<environment_context>\n<cwd>/x</cwd>\n</environment_context>"
    _write(
        tmp_path / ".codex/sessions/2026/01/02/rollout-a.jsonl",
        _codex(folder, _ID, originator="codex_cli_rs"),
        {"type": "turn_context", "payload": {"model": "gpt-x"}},
        _item("user", context),
        _item("user", "Add a test"),
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Add a test"}},
        _item("assistant", "Added."),
        _item("user", context),
        _item("user", "Again"),
        _item("assistant", "Done."),
    )
    _write(
        tmp_path / ".codex/session_index.jsonl",
        {"id": _ID, "thread_name": "Old"},
        {"id": _ID, "thread_name": "New name"},
        {"id": _OTHER_ID, "thread_name": "Other"},
    )

    [session] = _list(tmp_path, folder)

    assert [(each.role, each.text) for each in session.messages] == [
        ("user", "Add a test"),
        ("assistant", "Added."),
        ("user", "Again"),
        ("assistant", "Done."),
    ]
    assert (session.title, session.model, session.resume_id) == ("New name", "gpt-x", _ID)


def test_codex_leaves_out_skynet_subagents_other_folders_and_archives(tmp_path: Path, folder: Path) -> None:
    """Only the user's own active threads of the folder show, and a rewound thread shows once."""
    sessions = tmp_path / ".codex/sessions"
    ids = [f"{digit * 8}-1111-4111-8111-111111111111" for digit in "3456"]
    _write(sessions / "rollout-skynet.jsonl", _codex(folder, ids[0], originator="skynet"), _item("user", "a"))
    _write(sessions / "rollout-sub.jsonl", _codex(folder, ids[1], source={"subagent": "review"}), _item("user", "b"))
    _write(sessions / "rollout-far.jsonl", _codex(folder.parent, ids[2]), _item("user", "c"))
    _write(tmp_path / ".codex/archived_sessions/rollout-old.jsonl", _codex(folder, ids[3]), _item("user", "d"))
    _write(sessions / "rollout-1.jsonl", _codex(folder, _ID), _item("user", "before"), changed=100)
    _write(sessions / "rollout-2.jsonl", _codex(folder, _ID), _item("user", "after"), changed=200)

    assert [each.title for each in _list(tmp_path, folder)] == ["after"]


def test_codex_reads_a_compressed_transcript(tmp_path: Path, folder: Path) -> None:
    """Codex compresses old transcripts, and a damaged one is left out."""
    sessions = tmp_path / ".codex/sessions"
    sessions.mkdir(parents=True)
    data = "\n".join(json.dumps(each) for each in (_codex(folder, _ID), _item("user", "packed"))).encode()
    with pa.output_stream(str(sessions / "rollout-a.jsonl.zst"), compression="zstd") as stream:
        stream.write(data)
    (sessions / "rollout-b.jsonl.zst").write_bytes(b"\x00" * 64)

    assert [each.title for each in _list(tmp_path, folder)] == ["packed"]


def test_pi_reads_the_active_branch(tmp_path: Path, folder: Path) -> None:
    """A branch that the user left gives no message, and Pi resumes by the file's path."""

    def entry(name: str, parent: str | None, role: str, text: str) -> dict[str, Any]:
        """Build a Pi message entry.

        Args:
            name: The entry's id.
            parent: The entry before it.
            role: Who wrote it.
            text: The text.

        Returns:
            The entry.
        """
        content = [{"type": "text", "text": text}]
        message = {"role": role, "content": content, "provider": "acme", "model": "pi-x"}
        return {"type": "message", "id": name, "parentId": parent, "message": message}

    path = _write(
        tmp_path / ".pi/agent/sessions/--x--/one.jsonl",
        {"type": "session", "id": _ID, "cwd": str(folder)},
        entry("a", None, "user", '<file name="/a.txt">\nbody\n</file>\nRead it'),
        entry("b", "a", "assistant", "left"),
        entry("c", "a", "assistant", "kept"),
    )
    _write(tmp_path / ".pi/agent/sessions/two.jsonl", {"type": "session", "id": _OTHER_ID, "cwd": "/elsewhere"})

    [session] = _list(tmp_path, folder)

    assert [each.text for each in session.messages][1:] == ["kept"]
    assert (session.id, session.resume_id, session.title) == (_ID, str(path), "Read it")
    assert session.model == "acme/pi-x"


def test_a_long_session_keeps_its_first_request_and_newest_messages(tmp_path: Path, folder: Path) -> None:
    """The count names all the messages, and the chat gets at most the limit."""
    turns = [_said(role, f"{role} {index}") for index in range(150) for role in ("user", "assistant")]
    _claude(tmp_path, folder, _ID, *turns)

    [session] = _list(tmp_path, folder)

    assert session.message_count == 300
    assert len(session.messages) == session_import.MAX_MESSAGES
    assert session.messages[0].text == "user 0"
    assert session.messages[-1].text == "assistant 149"


def test_a_too_long_line_is_skipped(tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader never holds more than one limited line, and goes on after a longer one."""
    monkeypatch.setattr(session_import, "_MAX_LINE_BYTES", 400)
    _claude(tmp_path, folder, _ID, _said("user", "x" * 5_000), _said("user", "short", folder), _said("assistant", "ok"))

    [session] = _list(tmp_path, folder)

    assert [each.text for each in session.messages] == ["short", "ok"]


def test_taken_and_unpicked_sessions_are_left_out(tmp_path: Path, folder: Path) -> None:
    """A session of a chat does not show, and an import reads only the picks. The files stay as they are."""
    first = _claude(tmp_path, folder, _ID, _said("user", "one", folder), _said("assistant", "ok"), changed=100)
    _claude(tmp_path, folder, _OTHER_ID, _said("user", "two", folder), _said("assistant", "ok"), changed=200)
    before = first.read_bytes()

    assert [each.title for each in _list(tmp_path, folder)] == ["two", "one"]
    assert [each.title for each in _list(tmp_path, folder, {("claude-code", _OTHER_ID)})] == ["one"]
    assert [each.title for each in _list(tmp_path, folder, only={("claude-code", FIRST, _ID)})] == ["one"]
    assert first.read_bytes() == before


def test_an_added_account_keeps_its_own_sessions(tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A session in an added account's folder carries that account, so its chat resumes there."""
    added = tmp_path / "work"
    rows = [CliAccount(FIRST, "one", "", default=True), CliAccount("work", "two", "")]
    monkeypatch.setattr(session_import, "accounts", lambda provider: rows if provider == "claude-code" else rows[:1])
    monkeypatch.setattr("core.local.cli_token_usage.account_folder", lambda _provider, _account: added)
    path = added / "projects" / project_folder_name(folder) / f"{_ID}.jsonl"
    _write(path, _said("user", "at work", folder), _said("assistant", "ok"))

    assert [(each.account, each.title) for each in _list(tmp_path, folder)] == [("work", "at work")]


class _AcpCli(AcpChatProvider):
    """An ACP CLI with two sessions."""

    async def list_sessions(self, folder: Path, limit: int) -> list[AcpSession]:
        """Return the sessions.

        Args:
            folder: The project folder.
            limit: The most sessions to return.

        Returns:
            Two sessions.
        """
        return [AcpSession("a", "Old one", "2026-01-01T00:00:00Z"), AcpSession("b", "", "2026-01-02T00:00:00Z")]

    async def read_history(self, folder: Path, session_id: str) -> list[tuple[Literal["user", "assistant"], str]]:
        """Return the messages of one session.

        Args:
            folder: The project folder.
            session_id: The session.

        Returns:
            The messages; none for "a".
        """
        return [("user", "fix it"), ("assistant", "done")] if session_id == "b" else []


async def test_an_acp_cli_lists_its_own_sessions(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A list reads no messages; a pick does, and leaves out a session with no request.

    Args:
        folder: The project folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(session_import, "PROVIDERS", {"acp:x": AcpProviderFactory(_AcpCli, "X")})
    listed = await list_acp_sessions("acp:x", folder, set())
    assert [(each.id, each.title, each.message_count) for each in listed] == [("b", "", 0), ("a", "Old one", 0)]
    assert [each.id for each in await list_acp_sessions("acp:x", folder, {("acp:x", "b")})] == ["a"]
    picks = {("acp:x", FIRST, "a"), ("acp:x", FIRST, "b")}
    (picked,) = await list_acp_sessions("acp:x", folder, set(), picks)
    assert (picked.resume_id, picked.title, picked.message_count, len(picked.messages)) == ("b", "fix it", 2, 2)
    assert await list_acp_sessions("nobody", folder, set()) == []
