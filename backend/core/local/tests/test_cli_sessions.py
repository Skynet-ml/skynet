"""Tests for finding and reading the chat of a stopped claude or codex CLI session.

Every test builds fake ``~/.claude`` and ``~/.codex`` folders in a temporary
directory and a fake open-files lookup, so no test reads the real home folder
or a real process.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import cli_sessions
from ..cli_sessions import CLAUDE, CODEX, MAX_TOOL_CHARS, CliSessions, SessionRoots

_CWD = "/Users/me/work/my.repo"
_SESSION = "11111111-2222-3333-4444-555555555555"


def fake_roots(tmp_path: Path) -> SessionRoots:
    """Build empty fake CLI home folders.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The roots.
    """
    roots = SessionRoots(claude=tmp_path / ".claude", codex=tmp_path / ".codex")
    (roots.claude / "sessions").mkdir(parents=True)
    (roots.claude / "projects").mkdir(parents=True)
    (roots.codex / "sessions").mkdir(parents=True)
    return roots


def _write_lines(path: Path, records: list[dict[str, Any]]) -> Path:
    """Write JSON lines to a file, making its folder.

    Args:
        path: The file.
        records: The objects, one per line.

    Returns:
        The path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


def write_claude_session(
    roots: SessionRoots, pid: int, records: list[dict[str, Any]], name: str | None = "Fix the bug"
) -> Path:
    """Write a Claude session record and its chat file.

    Args:
        roots: The fake roots.
        pid: The CLI process id.
        records: The chat lines.
        name: The session name in the record.

    Returns:
        The chat file.
    """
    record = {"pid": pid, "sessionId": _SESSION, "cwd": _CWD, "name": name}
    (roots.claude / "sessions" / f"{pid}.json").write_text(json.dumps(record), encoding="utf-8")
    return _write_lines(roots.claude / "projects" / "-Users-me-work-my-repo" / f"{_SESSION}.jsonl", records)


def _user(content: Any, **flags: Any) -> dict[str, Any]:
    """Build a Claude user line.

    Args:
        content: A string or blocks.
        **flags: More line fields.

    Returns:
        The line.
    """
    return {"type": "user", "message": {"role": "user", "content": content}, **flags}


def _assistant(*blocks: dict[str, Any]) -> dict[str, Any]:
    """Build a Claude assistant line.

    Args:
        *blocks: The content blocks.

    Returns:
        The line.
    """
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


CLAUDE_CHAT = [
    {"type": "custom-title", "customTitle": "Older title", "sessionId": _SESSION},
    {"type": "data-flow-records", "records": []},
    _user("<command-name>/clear</command-name>"),
    _user("Please fix the login bug"),
    _user("Caveat text", isMeta=True),
    _assistant({"type": "thinking", "thinking": "hidden"}, {"type": "text", "text": "I will look."}),
    _assistant({"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}),
    _user([{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "print(1)"}]}]),
    _assistant({"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "false"}}),
    _user([{"type": "tool_result", "tool_use_id": "t2", "content": "exit 1", "is_error": True}]),
    _user("Side task", isSidechain=True),
    _assistant({"type": "text", "text": "Fixed."}),
    _user([{"type": "text", "text": "Thanks, now add a test"}]),
]


def test_claude_summary_reads_the_session_record_and_the_chat(tmp_path: Path) -> None:
    """A Claude stop gets its name and message count; noise lines do not count."""
    roots = fake_roots(tmp_path)
    write_claude_session(roots, 41, CLAUDE_CHAT)

    summary = CliSessions(roots, open_files=lambda pid: []).summary(CLAUDE, [41])

    assert summary is not None
    assert summary["title"] == "Fix the bug"
    assert summary["message_count"] == 6
    assert summary["updated_at"]
    assert Path(summary["path"]).is_file()
    assert Path(summary["path"]).is_relative_to(tmp_path)


def test_claude_title_falls_back_to_the_custom_title(tmp_path: Path) -> None:
    """Without a session name the card uses the chat's custom title."""
    roots = fake_roots(tmp_path)
    write_claude_session(roots, 41, CLAUDE_CHAT, name=None)

    summary = CliSessions(roots, open_files=lambda pid: []).summary(CLAUDE, [41])

    assert summary is not None
    assert summary["title"] == "Older title"


def test_claude_chat_joins_tool_results_to_their_calls(tmp_path: Path) -> None:
    """The full chat has user and assistant texts and tool calls with their outputs, in order."""
    roots = fake_roots(tmp_path)
    write_claude_session(roots, 41, CLAUDE_CHAT)

    chat = CliSessions(roots, open_files=lambda pid: []).chat(CLAUDE, [41])

    assert chat is not None
    assert chat["cli"] == CLAUDE
    assert chat["total"] == 6
    assert [(m["role"], m.get("text") or m.get("name")) for m in chat["messages"]] == [
        ("user", "Please fix the login bug"),
        ("assistant", "I will look."),
        ("tool", "Read"),
        ("tool", "Bash"),
        ("assistant", "Fixed."),
        ("user", "Thanks, now add a test"),
    ]
    read, bash = chat["messages"][2], chat["messages"][3]
    assert json.loads(read["input"]) == {"file_path": "a.py"}
    assert read["output"] == "print(1)"
    assert read["is_error"] is False
    assert bash["output"] == "exit 1"
    assert bash["is_error"] is True


def test_claude_chat_file_is_found_by_session_id_when_the_folder_name_differs(tmp_path: Path) -> None:
    """A project folder that the slug rule misses is still found by the session id."""
    roots = fake_roots(tmp_path)
    write_claude_session(roots, 41, CLAUDE_CHAT)
    slugged = roots.claude / "projects" / "-Users-me-work-my-repo"
    slugged.rename(roots.claude / "projects" / "other-name")

    assert CliSessions(roots, open_files=lambda pid: []).summary(CLAUDE, [41]) is not None


def test_claude_session_id_with_a_path_is_refused(tmp_path: Path) -> None:
    """A session record whose id is a path reads nothing outside the projects folder."""
    roots = fake_roots(tmp_path)
    _write_lines(tmp_path / "secret.jsonl", [_user("secret")])
    record = {"pid": 41, "sessionId": "../../secret", "cwd": _CWD}
    (roots.claude / "sessions" / "41.json").write_text(json.dumps(record), encoding="utf-8")

    finder = CliSessions(roots, open_files=lambda pid: [])

    assert finder.summary(CLAUDE, [41]) is None
    assert finder.chat(CLAUDE, [41]) is None


def test_claude_chat_file_linked_outside_the_projects_folder_is_refused(tmp_path: Path) -> None:
    """A chat file that is a symlink to a file outside the projects folder is not read."""
    roots = fake_roots(tmp_path)
    path = write_claude_session(roots, 41, CLAUDE_CHAT)
    outside = _write_lines(tmp_path / "secret.jsonl", [_user("secret")])
    path.unlink()
    path.symlink_to(outside)

    finder = CliSessions(roots, open_files=lambda pid: [])

    assert finder.summary(CLAUDE, [41]) is None
    assert finder.chat(CLAUDE, [41]) is None


def test_pasted_markup_is_kept_and_only_cli_tags_are_noise(tmp_path: Path) -> None:
    """A user message of pasted HTML stays in the chat; a CLI plumbing tag does not."""
    roots = fake_roots(tmp_path)
    write_claude_session(roots, 41, [_user("<system-reminder>x</system-reminder>"), _user("<svg><path/></svg>")])
    finder = CliSessions(roots, open_files=lambda pid: [])

    chat = finder.chat(CLAUDE, [41])

    assert chat is not None
    assert [m["text"] for m in chat["messages"]] == ["<svg><path/></svg>"]
    summary = finder.summary(CLAUDE, [41])
    assert summary is not None
    assert summary["message_count"] == 1


def test_a_stop_without_a_session_file_has_no_summary(tmp_path: Path) -> None:
    """A CLI process with no session record or open rollout gets no summary and no chat."""
    finder = CliSessions(fake_roots(tmp_path), open_files=lambda pid: [])

    assert finder.summary(CLAUDE, [41]) is None
    assert finder.summary(CODEX, [42]) is None
    assert finder.chat(CODEX, [42]) is None


def test_summary_reads_only_new_lines_on_the_next_call(tmp_path: Path) -> None:
    """A second summary counts the lines appended since the first, and waits for an unfinished line."""
    roots = fake_roots(tmp_path)
    path = write_claude_session(roots, 41, [_user("one")])
    finder = CliSessions(roots, open_files=lambda pid: [])
    first = finder.summary(CLAUDE, [41])
    assert first is not None
    assert first["message_count"] == 1

    with path.open("a", encoding="utf-8") as chat:
        chat.write(json.dumps(_user("two")) + "\n" + json.dumps(_user("three"))[:10])
    second = finder.summary(CLAUDE, [41])
    assert second is not None
    assert second["message_count"] == 2

    with path.open("a", encoding="utf-8") as chat:
        chat.write(json.dumps(_user("three"))[10:] + "\n")
    third = finder.summary(CLAUDE, [41])
    assert third is not None
    assert third["message_count"] == 3


def test_chat_keeps_the_newest_messages_and_clips_long_outputs(tmp_path: Path, monkeypatch: Any) -> None:
    """A long chat returns only the newest messages, and a long tool output is clipped."""
    monkeypatch.setattr(cli_sessions, "MAX_CHAT_MESSAGES", 3)
    roots = fake_roots(tmp_path)
    records = [_user(f"message {index}") for index in range(10)]
    records += [
        _assistant({"type": "tool_use", "id": "t9", "name": "Bash", "input": {"command": "yes"}}),
        _user([{"type": "tool_result", "tool_use_id": "t9", "content": "y" * (MAX_TOOL_CHARS + 50)}]),
    ]
    write_claude_session(roots, 41, records)

    chat = CliSessions(roots, open_files=lambda pid: []).chat(CLAUDE, [41])

    assert chat is not None
    assert chat["total"] == 11
    assert [m.get("text") for m in chat["messages"][:2]] == ["message 8", "message 9"]
    tool = chat["messages"][2]
    assert tool["clipped"] is True
    assert len(tool["output"]) == MAX_TOOL_CHARS + 1


def test_chat_reads_only_new_lines_and_joins_a_late_tool_result(tmp_path: Path) -> None:
    """A second chat call adds the appended messages, and a later result joins its earlier call."""
    roots = fake_roots(tmp_path)
    path = write_claude_session(
        roots, 41, [_user("one"), _assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {}})]
    )
    finder = CliSessions(roots, open_files=lambda pid: [])
    first = finder.chat(CLAUDE, [41])
    assert first is not None
    assert first["messages"][1]["output"] is None

    with path.open("a", encoding="utf-8") as chat:
        chat.write(json.dumps(_user([{"type": "tool_result", "tool_use_id": "t1", "content": "done"}])) + "\n")
        chat.write(json.dumps(_user("two")) + "\n")
    second = finder.chat(CLAUDE, [41])

    assert second is not None
    assert second["total"] == 3
    assert [m.get("text") or m.get("output") for m in second["messages"]] == ["one", "done", "two"]
    assert first["messages"][1]["output"] is None


def test_retain_drops_the_scans_of_other_files(tmp_path: Path) -> None:
    """Only the scans of the kept chat files stay cached, and a dropped file reads again from the start."""
    roots = fake_roots(tmp_path)
    files = {pid: _write_lines(roots.codex / "sessions" / f"rollout-{pid}.jsonl", []) for pid in (1, 2, 3)}
    finder = CliSessions(roots, open_files=lambda pid: [str(files[pid])])
    for pid in (1, 2, 3):
        assert finder.summary(CODEX, [pid]) is not None

    finder.retain([str(files[1]), str(files[3])])

    assert set(finder._scans) == {files[1], files[3]}
    assert finder.summary(CODEX, [2]) is not None
    assert files[2] in finder._scans


def test_tool_calls_without_an_id_do_not_take_each_other_s_results(tmp_path: Path) -> None:
    """A result with no id does not join a call with no id; it is dropped."""
    roots = fake_roots(tmp_path)
    write_claude_session(
        roots,
        41,
        [
            _assistant({"type": "tool_use", "name": "Read", "input": {}}),
            _user([{"type": "tool_result", "content": "orphan"}]),
            _assistant({"type": "tool_use", "name": "Bash", "input": {}}),
        ],
    )

    chat = CliSessions(roots, open_files=lambda pid: []).chat(CLAUDE, [41])

    assert chat is not None
    assert [(m["name"], m["output"]) for m in chat["messages"]] == [("Read", None), ("Bash", None)]


def _codex_rollout(roots: SessionRoots) -> Path:
    """Write a Codex rollout file and its thread name.

    Args:
        roots: The fake roots.

    Returns:
        The rollout file.
    """
    _write_lines(
        roots.codex / "session_index.jsonl",
        [{"id": "s-1", "thread_name": "Old name"}, {"id": "s-1", "thread_name": "Speed up tests"}],
    )

    def item(payload: dict[str, Any]) -> dict[str, Any]:
        """Wrap a payload as a response item line.

        Args:
            payload: The payload.

        Returns:
            The line.
        """
        return {"type": "response_item", "payload": payload}

    return _write_lines(
        roots.codex / "sessions" / "2026" / "12" / "03" / "rollout-2026-12-03T10-00-00-s-1.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "s-1", "cwd": "/Users/me/app"}},
            item({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]}),
            item(
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "# AGENTS.md instructions x"}],
                }
            ),
            item(
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}],
                }
            ),
            item(
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Make the tests faster"}],
                }
            ),
            item({"type": "reasoning", "summary": []}),
            item({"type": "function_call", "name": "shell", "arguments": '{"cmd":"ls"}', "call_id": "c1"}),
            item({"type": "function_call_output", "call_id": "c1", "output": "a\nb"}),
            item({"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch", "call_id": "c2"}),
            item(
                {"type": "custom_tool_call_output", "call_id": "c2", "output": [{"type": "input_text", "text": "Done"}]}
            ),
            item(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Tests run in half the time."}],
                }
            ),
            {"type": "event_msg", "payload": {"type": "token_count"}},
        ],
    )


def test_codex_session_is_the_rollout_file_its_process_has_open(tmp_path: Path) -> None:
    """A Codex stop gets the rollout file its child process holds, with the thread name as its title."""
    roots = fake_roots(tmp_path)
    rollout = _codex_rollout(roots)
    open_files = {50: ["/usr/lib/libc.dylib"], 51: ["/dev/null", str(rollout)]}
    finder = CliSessions(roots, open_files=lambda pid: open_files.get(pid, []))

    summary = finder.summary(CODEX, [50, 51])
    chat = finder.chat(CODEX, [50, 51])

    assert summary is not None
    assert summary["title"] == "Speed up tests"
    assert summary["message_count"] == 4
    assert summary["path"] == str(rollout)
    assert chat is not None
    assert [(m["role"], m.get("text") or m.get("name")) for m in chat["messages"]] == [
        ("user", "Make the tests faster"),
        ("tool", "shell"),
        ("tool", "apply_patch"),
        ("assistant", "Tests run in half the time."),
    ]
    assert chat["messages"][1]["output"] == "a\nb"
    assert chat["messages"][2]["output"] == "Done"


def test_codex_lookup_runs_the_open_files_lookup_once_per_pid_in_the_cache_window(tmp_path: Path) -> None:
    """Status polls reuse a pid's Codex lookup for 30 s, then look again."""
    roots = fake_roots(tmp_path)
    rollout = _codex_rollout(roots)
    calls: list[int] = []
    now = [100.0]

    def open_files(pid: int) -> list[str]:
        """Record the lookup and list the pid's open files.

        Args:
            pid: The process id.

        Returns:
            The rollout file for pid 51, else nothing.
        """
        calls.append(pid)
        return [str(rollout)] if pid == 51 else []

    finder = CliSessions(roots, open_files=open_files, clock=lambda: now[0])

    for _ in range(3):
        assert finder.summary(CODEX, [50, 51]) is not None
    assert calls == [50, 51]
    now[0] += 30.0
    assert finder.summary(CODEX, [50, 51]) is not None
    assert calls == [50, 51, 50, 51]


def test_codex_lookup_looks_again_when_the_cached_rollout_file_is_gone(tmp_path: Path) -> None:
    """A cached rollout that no longer exists does not stay the session."""
    roots = fake_roots(tmp_path)
    rollout = _codex_rollout(roots)
    calls: list[int] = []

    def open_files(pid: int) -> list[str]:
        """Record the lookup and list the rollout file while it exists.

        Args:
            pid: The process id.

        Returns:
            The rollout file, or nothing after it is deleted.
        """
        calls.append(pid)
        return [str(rollout)] if rollout.is_file() else []

    finder = CliSessions(roots, open_files=open_files, clock=lambda: 0.0)

    assert finder.summary(CODEX, [51]) is not None
    rollout.unlink()
    assert finder.summary(CODEX, [51]) is None
    assert calls == [51, 51]


def test_claude_blank_texts_are_not_messages(tmp_path: Path) -> None:
    """User and assistant texts that hold only whitespace do not show or count."""
    roots = fake_roots(tmp_path)
    chat_lines = [
        _user("Fix it"),
        _assistant({"type": "text", "text": "\n\n"}, {"type": "text", "text": "Done."}),
        _user("   "),
        _user([{"type": "text", "text": " \t"}]),
    ]
    write_claude_session(roots, 41, chat_lines)

    chat = CliSessions(roots, open_files=lambda pid: []).chat(CLAUDE, [41])

    assert chat is not None
    assert chat["total"] == 2
    assert [(m["role"], m["text"]) for m in chat["messages"]] == [("user", "Fix it"), ("assistant", "Done.")]


def test_codex_open_file_outside_the_sessions_folder_is_ignored(tmp_path: Path) -> None:
    """An open rollout-named file outside ``~/.codex/sessions`` is never read."""
    roots = fake_roots(tmp_path)
    outside = _write_lines(tmp_path / "rollout-elsewhere.jsonl", [{"type": "session_meta", "payload": {}}])
    finder = CliSessions(roots, open_files=lambda pid: [str(outside)])

    assert finder.summary(CODEX, [50]) is None
    assert finder.chat(CODEX, [50]) is None


def test_lsof_open_files_reads_the_name_lines(monkeypatch: Any) -> None:
    """The lsof lookup skips name lookups and keeps only the path lines of its output."""

    class Done:
        """A finished ``lsof`` run."""

        stdout = "p51\nfcwd\nn/Users/me\nf12\nn/Users/me/.codex/sessions/rollout-1.jsonl\n"

    commands: list[list[str]] = []
    monkeypatch.setattr(cli_sessions.subprocess, "run", lambda command, **kwargs: commands.append(command) or Done())

    assert cli_sessions.lsof_open_files(51) == ["/Users/me", "/Users/me/.codex/sessions/rollout-1.jsonl"]
    assert commands == [["lsof", "-n", "-P", "-p", "51", "-Fn"]]
