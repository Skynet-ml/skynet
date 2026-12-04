"""Find and read the chat of a claude or codex CLI process that plan calibration stops.

Plan calibration lists the CLI processes it would stop (SKY-1138). For each
one this module finds the session file and reads it as a read-only chat:

- Claude writes ``~/.claude/sessions/<pid>.json`` with the ``sessionId``,
  ``cwd`` and ``name``. The chat is
  ``~/.claude/projects/<cwd slug>/<sessionId>.jsonl``.
- Codex keeps its rollout file ``~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl``
  open while it runs, so the file comes from the process's open files.

Only files under the two roots are read, and only for a pid the caller got
from its own process list; no path ever comes from a client. The roots and
the open-files lookup are injectable, so tests use temporary folders and
fake processes.

A chat file can hold hundreds of megabytes. One scan per file keeps its place
and reads only new bytes on the next call. It feeds both the summary and the
full chat, which keeps only the last :data:`MAX_CHAT_MESSAGES` messages with
long texts clipped.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

CLAUDE = "claude"
CODEX = "codex"

# The full chat returns at most this many messages, the newest ones.
MAX_CHAT_MESSAGES = 400
# User and assistant texts longer than this are clipped.
MAX_TEXT_CHARS = 20_000
# Tool inputs and outputs longer than this are clipped.
MAX_TOOL_CHARS = 4_000
MAX_TITLE_CHARS = 80
_LSOF_TIMEOUT_SECONDS = 5.0
# The status poll runs every few seconds; this keeps lsof to one call per pid in this window.
OPEN_FILES_TTL_SECONDS = 30.0
_CLAUDE_SKIP_FLAGS = ("isMeta", "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly")
_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

OpenFiles = Callable[[int], Sequence[str]]


@dataclass(frozen=True)
class SessionRoots:
    """The CLI home folders that hold the session files."""

    claude: Path
    codex: Path


def default_roots() -> SessionRoots:
    """Return the real ``~/.claude`` and ``~/.codex`` folders.

    Returns:
        The roots under the user's home folder.
    """
    home = Path.home()
    return SessionRoots(claude=home / ".claude", codex=home / ".codex")


def lsof_open_files(pid: int) -> list[str]:
    """List the files one process has open, with ``lsof``.

    Args:
        pid: The process id.

    Returns:
        The open paths; empty when ``lsof`` is missing, fails or times out.
    """
    try:
        out = subprocess.run(
            # -n and -P skip host and port name lookups, which can wait on DNS.
            ["lsof", "-n", "-P", "-p", str(pid), "-Fn"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_LSOF_TIMEOUT_SECONDS,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line[1:] for line in out.splitlines() if line.startswith("n/")]


@dataclass(frozen=True)
class CliSession:
    """One CLI process's chat file and what the CLI says about it."""

    cli: str
    path: Path
    name: str | None
    session_id: str | None


@dataclass
class _Scan:
    """The running summary and newest messages of one chat file, up to ``offset`` bytes."""

    offset: int = 0
    count: int = 0
    first_user: str | None = None
    title: str | None = None
    session_id: str | None = None
    # A lambda, so the cap is read when the scan starts (tests lower it).
    kept: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=MAX_CHAT_MESSAGES))
    # The kept tool calls by id, so a later result can join its call.
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)


def _inside(path: Path, root: Path) -> bool:
    """Tell whether a path, after symlinks, is inside a root folder.

    Args:
        path: The path.
        root: The root folder.

    Returns:
        ``True`` when the real path is under the real root.
    """
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """Clip a text to a length.

    Args:
        text: The text.
        limit: The longest text kept.

    Returns:
        The text, with ``…`` when clipped, and whether it was clipped.
    """
    if len(text) <= limit:
        return text, False
    return text[:limit] + "…", True


def _one_line(text: str, limit: int) -> str:
    """Collapse a text to one clipped line, for a title or a preview.

    Args:
        text: The text.
        limit: The longest line kept.

    Returns:
        The line.
    """
    return _clip(" ".join(text.split()), limit)[0]


# Only the CLIs' own plumbing tags; a user who pastes HTML or SVG keeps it.
_NOISE_TAG = re.compile(
    r"<(command-name|command-message|command-args|local-command-stdout|local-command-stderr"
    r"|local-command-caveat|system-reminder|bash-input|bash-stdout|bash-stderr|task-notification"
    r"|user-prompt-submit-hook|environment_context|user_instructions|turn_aborted|user_shell_command)\b"
)


def _is_noise(text: str) -> bool:
    """Tell whether a user text is CLI plumbing, not something the user typed.

    Both CLIs put context and command echoes into user turns as one tag
    block (``<environment_context>…``, ``<command-name>…``), and Codex adds
    the AGENTS.md text as a user turn.

    Args:
        text: The user text.

    Returns:
        ``True`` for an empty text, a whole tag block or the AGENTS.md text.
    """
    stripped = text.strip()
    if not stripped:
        return True
    if _NOISE_TAG.match(stripped):
        return True
    return stripped.startswith("# AGENTS.md instructions")


def _block_text(content: Any) -> str:
    """Join the text of a string or a list of content blocks.

    Args:
        content: A string, or blocks with a ``text`` field.

    Returns:
        The joined text; blocks without text (images) are left out.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [block.get("text") for block in content if isinstance(block, dict)]
        return "\n".join(part for part in parts if isinstance(part, str))
    return ""


def _as_text(value: Any) -> str:
    """Show a tool input or output value as text.

    Args:
        value: A string, or any JSON value.

    Returns:
        The string, or the value as indented JSON.
    """
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def _text_message(role: str, text: str) -> dict[str, Any]:
    """Build a user or assistant message.

    Args:
        role: ``user`` or ``assistant``.
        text: The full text.

    Returns:
        ``{role, text, clipped}``.
    """
    clipped_text, clipped = _clip(text, MAX_TEXT_CHARS)
    return {"role": role, "text": clipped_text, "clipped": clipped}


def _tool_call(call_id: str, name: str, value: Any) -> dict[str, Any]:
    """Build a tool call message; its result fills in later.

    Args:
        call_id: The CLI's call id, which its result names.
        name: The tool name.
        value: The tool input.

    Returns:
        ``{role: "tool", id, name, input, output: None, is_error, clipped}``.
    """
    text, clipped = _clip(_as_text(value), MAX_TOOL_CHARS)
    return {
        "role": "tool",
        "id": call_id,
        "name": name,
        "input": text,
        "output": None,
        "is_error": False,
        "clipped": clipped,
    }


def _tool_result(call_id: str, value: Any, is_error: bool = False) -> dict[str, Any]:
    """Build a tool result, which joins its call.

    Args:
        call_id: The call it answers.
        value: The output.
        is_error: Whether the tool failed.

    Returns:
        ``{role: "tool_result", id, output, is_error, clipped}``.
    """
    text, clipped = _clip(_as_text(value), MAX_TOOL_CHARS)
    return {"role": "tool_result", "id": call_id, "output": text, "is_error": is_error, "clipped": clipped}


def _claude_messages(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the chat messages of one Claude session line.

    Args:
        record: One JSON line.

    Returns:
        The user texts, assistant texts, tool calls and tool results it holds.
    """
    kind = record.get("type")
    message = record.get("message")
    if kind not in ("user", "assistant") or not isinstance(message, dict):
        return []
    if any(record.get(flag) for flag in _CLAUDE_SKIP_FLAGS):
        return []
    content = message.get("content")
    if isinstance(content, str):
        blank = not content.strip() or (kind == "user" and _is_noise(content))
        return [] if blank else [_text_message(kind, content)]
    if not isinstance(content, list):
        return []
    found: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text" and isinstance(block.get("text"), str):
            text = block["text"]
            if text.strip() and not (kind == "user" and _is_noise(text)):
                found.append(_text_message(kind, text))
        elif block_type == "tool_use":
            found.append(_tool_call(str(block.get("id") or ""), str(block.get("name") or ""), block.get("input")))
        elif block_type == "tool_result":
            found.append(
                _tool_result(
                    str(block.get("tool_use_id") or ""), _block_text(block.get("content")), bool(block.get("is_error"))
                )
            )
    return found


def _codex_messages(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the chat messages of one Codex rollout line.

    Args:
        record: One JSON line.

    Returns:
        The user texts, assistant texts, tool calls and tool results it holds.
    """
    payload = record.get("payload")
    if record.get("type") != "response_item" or not isinstance(payload, dict):
        return []
    kind = payload.get("type")
    if kind == "message":
        role = payload.get("role")
        if role not in ("user", "assistant"):
            return []
        text = _block_text(payload.get("content"))
        if role == "user" and _is_noise(text):
            return []
        return [_text_message(str(role), text)] if text.strip() else []
    if kind == "function_call":
        return [_tool_call(str(payload.get("call_id") or ""), str(payload.get("name") or ""), payload.get("arguments"))]
    if kind == "custom_tool_call":
        return [_tool_call(str(payload.get("call_id") or ""), str(payload.get("name") or ""), payload.get("input"))]
    if kind in ("function_call_output", "custom_tool_call_output"):
        output = payload.get("output")
        return [
            _tool_result(str(payload.get("call_id") or ""), _block_text(output) if isinstance(output, list) else output)
        ]
    return []


def _claude_meta(record: dict[str, Any], scan: _Scan) -> None:
    """Keep a Claude line's custom title in the scan.

    Args:
        record: One JSON line.
        scan: The scan to update.
    """
    if record.get("type") == "custom-title" and isinstance(record.get("customTitle"), str):
        scan.title = record["customTitle"]


def _codex_meta(record: dict[str, Any], scan: _Scan) -> None:
    """Keep a Codex rollout's session id in the scan.

    Args:
        record: One JSON line.
        scan: The scan to update.
    """
    payload = record.get("payload")
    if record.get("type") == "session_meta" and isinstance(payload, dict) and scan.session_id is None:
        scan.session_id = str(payload.get("id") or "") or None


# Cheap byte tests that skip the many lines with no chat in them before a
# JSON parse; a line that passes is still checked after the parse.
_CLAUDE_HINTS = (b'"user"', b'"assistant"', b'"custom-title"')
_CODEX_HINTS = (b'"response_item"', b'"session_meta"')


def _records(lines: Iterable[bytes], hints: Sequence[bytes]) -> Iterator[dict[str, Any]]:
    """Parse the JSON lines that may hold chat.

    Args:
        lines: Raw lines.
        hints: Byte strings; a line with none of them is skipped.

    Yields:
        Each parsed object; broken lines are skipped.
    """
    for line in lines:
        if not any(hint in line for hint in hints):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def _complete_lines(chat: BinaryIO, budget: int, scan: _Scan) -> Iterator[bytes]:
    """Read whole lines and move the scan offset past each one.

    Args:
        chat: The file, at the scan offset.
        budget: The bytes to read at most (up to the size seen at the start).
        scan: The scan whose offset moves.

    Yields:
        Each line that ends in a newline; a line the CLI is still writing
        stops the read and waits for the next scan.
    """
    while budget > 0:
        line = chat.readline(budget)
        if not line.endswith(b"\n"):
            return
        budget -= len(line)
        scan.offset += len(line)
        yield line


def _keep(message: dict[str, Any], scan: _Scan) -> None:
    """Add one chat message to the scan's newest messages.

    A tool result joins its kept call and is not a message of its own. A
    call or result with no id joins nothing.

    Args:
        message: A message from ``_claude_messages`` or ``_codex_messages``.
        scan: The scan to update.
    """
    if message["role"] == "tool_result":
        call = scan.calls.pop(message["id"], None) if message["id"] else None
        if call is not None:
            call["output"] = message["output"]
            call["is_error"] = message["is_error"]
            call["clipped"] = call["clipped"] or message["clipped"]
        return
    scan.count += 1
    if message["role"] == "user":
        scan.first_user = scan.first_user or message["text"]
    if message["role"] == "tool" and message["id"]:
        scan.calls[message["id"]] = message
    kept = scan.kept
    if len(kept) == kept.maxlen and kept[0]["role"] == "tool":
        scan.calls.pop(kept[0]["id"], None)
    kept.append(message)


class CliSessions:
    """Find each CLI process's session and read its summary and chat."""

    def __init__(
        self,
        roots: SessionRoots | None = None,
        open_files: OpenFiles = lsof_open_files,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the finder to its roots, its open-files lookup and its clock.

        Args:
            roots: The CLI home folders; the real ones by default.
            open_files: Lists the files a process has open.
            clock: Monotonic seconds, for the Codex lookup cache.
        """
        self._roots = roots or default_roots()
        self._open_files = open_files
        self._clock = clock
        self._scans: dict[Path, _Scan] = {}
        self._codex_found: dict[int, tuple[float, CliSession | None]] = {}
        self._lock = threading.Lock()

    def _claude(self, pid: int) -> CliSession | None:
        """Find a Claude process's chat file from its session record.

        Args:
            pid: The process id.

        Returns:
            The session, or ``None`` without a record or a chat file.
        """
        sessions = self._roots.claude / "sessions"
        try:
            record = json.loads((sessions / f"{pid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        session_id = record.get("sessionId") if isinstance(record, dict) else None
        if not isinstance(session_id, str) or not _SESSION_ID.match(session_id):
            return None
        cwd = record.get("cwd") if isinstance(record.get("cwd"), str) else None
        name = record.get("name") if isinstance(record.get("name"), str) else None
        projects = self._roots.claude / "projects"
        if cwd:
            path = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{session_id}.jsonl"
            if path.is_file() and _inside(path, projects):
                return CliSession(CLAUDE, path, name, session_id)
        # The folder name rule is Claude's and may change; the session id is unique.
        for path in sorted(projects.glob(f"*/{session_id}.jsonl")):
            if path.is_file() and _inside(path, projects):
                return CliSession(CLAUDE, path, name, session_id)
        return None

    def _codex(self, pid: int) -> CliSession | None:
        """Find a Codex process's rollout file, with a short per-pid cache.

        Args:
            pid: The process id.

        Returns:
            The session, or ``None`` when it has no rollout file open.
        """
        now = self._clock()
        with self._lock:
            for old in [key for key, (at, _) in self._codex_found.items() if now - at >= OPEN_FILES_TTL_SECONDS]:
                del self._codex_found[old]
            cached = self._codex_found.get(pid)
        if cached is not None and (cached[1] is None or cached[1].path.is_file()):
            return cached[1]
        session = self._codex_open_rollout(pid)
        with self._lock:
            self._codex_found[pid] = (now, session)
        return session

    def _codex_open_rollout(self, pid: int) -> CliSession | None:
        """Find the rollout file a Codex process has open.

        Args:
            pid: The process id.

        Returns:
            The session, or ``None`` when it has no rollout file open.
        """
        sessions = self._roots.codex / "sessions"
        for raw in reversed(list(self._open_files(pid))):
            path = Path(raw)
            rollout = path.name.startswith("rollout-") and path.suffix == ".jsonl"
            if rollout and path.is_file() and _inside(path, sessions):
                return CliSession(CODEX, path, None, None)
        return None

    def locate(self, cli: str, pids: Sequence[int]) -> CliSession | None:
        """Find the session of a CLI process.

        Args:
            cli: ``claude`` or ``codex``.
            pids: The CLI process and then its child processes; the first
                that maps to a session wins, since a launcher's child can
                hold the file.

        Returns:
            The session, or ``None``.
        """
        find = {CLAUDE: self._claude, CODEX: self._codex}.get(cli)
        if find is None:
            return None
        for pid in pids:
            session = find(pid)
            if session is not None:
                return session
        return None

    def _codex_title(self, session_id: str | None) -> str | None:
        """Read a Codex thread name from ``session_index.jsonl``.

        Args:
            session_id: The rollout's session id.

        Returns:
            The newest name for the id, or ``None``.
        """
        if not session_id:
            return None
        title = None
        try:
            with (self._roots.codex / "session_index.jsonl").open("rb") as index:
                for record in _records(index.readlines(), (session_id.encode(),)):
                    if record.get("id") == session_id and isinstance(record.get("thread_name"), str):
                        title = record["thread_name"]
        except OSError:
            return None
        return title

    def _scan(self, session: CliSession) -> _Scan:
        """Bring the file's scan up to date, reading only the new bytes.

        Args:
            session: The session.

        Returns:
            The summary scan.
        """
        messages = _claude_messages if session.cli == CLAUDE else _codex_messages
        meta = _claude_meta if session.cli == CLAUDE else _codex_meta
        hints = _CLAUDE_HINTS if session.cli == CLAUDE else _CODEX_HINTS
        with self._lock:
            scan = self._scans.get(session.path)
            size = session.path.stat().st_size
            if scan is None or size < scan.offset:
                scan = _Scan()
                self._scans[session.path] = scan
            with session.path.open("rb") as chat:
                chat.seek(scan.offset)
                # Line by line, so a large first scan never holds the whole file.
                for record in _records(_complete_lines(chat, size - scan.offset, scan), hints):
                    meta(record, scan)
                    for message in messages(record):
                        _keep(message, scan)
            return scan

    def retain(self, paths: Iterable[str]) -> None:
        """Drop the scans of chat files that no current CLI process uses.

        Args:
            paths: The chat files to keep, as summary ``path`` values.
        """
        keep = {Path(path) for path in paths}
        with self._lock:
            for path in [path for path in self._scans if path not in keep]:
                del self._scans[path]

    def _card(self, session: CliSession, scan: _Scan) -> dict[str, Any]:
        """Build a session's card fields from its up-to-date scan.

        Args:
            session: The session.
            scan: Its scan from :meth:`_scan`.

        Returns:
            ``{title, message_count, updated_at, path}``, where ``path`` is
            the chat file.

        Raises:
            OSError: The chat file is gone.
        """
        updated = datetime.fromtimestamp(session.path.stat().st_mtime, UTC).isoformat()
        title = session.name or scan.title or self._codex_title(scan.session_id) or scan.first_user
        return {
            "title": _one_line(title, MAX_TITLE_CHARS) if title else None,
            "message_count": scan.count,
            "updated_at": updated,
            "path": str(session.path),
        }

    def summary(self, cli: str, pids: Sequence[int]) -> dict[str, Any] | None:
        """Summarize a CLI process's chat for its card.

        Args:
            cli: ``claude`` or ``codex``.
            pids: The process and its children, as for :meth:`locate`.

        Returns:
            The fields of :meth:`_card`; ``None`` without a chat file.
        """
        session = self.locate(cli, pids)
        if session is None:
            return None
        try:
            return self._card(session, self._scan(session))
        except OSError:
            return None

    def chat(self, cli: str, pids: Sequence[int]) -> dict[str, Any] | None:
        """Read a CLI process's full chat as normalized messages.

        Tool results join their calls, so a message is a user text, an
        assistant text or a tool call with its input and output.

        Args:
            cli: ``claude`` or ``codex``.
            pids: The process and its children, as for :meth:`locate`.

        Returns:
            ``{summary fields, messages, total}``; ``messages`` holds the
            last :data:`MAX_CHAT_MESSAGES` of ``total``. ``None`` without a
            chat file.
        """
        session = self.locate(cli, pids)
        if session is None:
            return None
        try:
            scan = self._scan(session)
            summary = self._card(session, scan)
        except OSError:
            return None
        with self._lock:
            # Copies, so a later scan that joins a tool result cannot change the reply.
            kept = [dict(message) for message in scan.kept]
            total = scan.count
        return {**summary, "cli": cli, "messages": kept, "total": total}
