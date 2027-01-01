"""Find the sessions that the user's own CLIs keep for a folder, and read their messages.

Ported from T3 Code's ``AgentSessionScanner.ts`` (MIT License, Copyright (c) T3 Tools Inc.).
Each CLI writes one JSONL transcript per session:

* Claude Code: ``<CLAUDE_CONFIG_DIR or ~/.claude>/projects/<folder name>/<session id>.jsonl``.
* Codex: ``<CODEX_HOME or ~/.codex>/sessions/**/rollout-*.jsonl``, or the same compressed as ``.jsonl.zst``.
* Pi: ``*.jsonl`` files in the Pi session folder.

A CLI that speaks ACP lists its sessions itself, so :func:`list_acp_sessions` asks the CLI and reads no file.

This module only reads those files, and Codex's ``session_index.jsonl`` for the thread names. It
never writes to them, never opens a credential file and never logs their content. A line that is
too long or is not JSON is skipped.
"""

from __future__ import annotations

import io
import json
import os
import re
from collections import deque
from collections.abc import Callable, Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

# dspy leaves a lazy numpy stand-in, and pyarrow fails on it unless a real numpy module loads first.
import numpy.version  # noqa: F401
import pyarrow as pa

from . import cli_settings
from .chat_providers.acp import AcpChatProvider
from .chat_providers.claude import project_folder_name
from .chat_providers.registry import PROVIDERS
from .cli_accounts import FIRST, AccountError, accounts
from .cli_probe import cli_folder_env
from .cli_token_usage import _account_roots, _walk

SessionProvider = Literal["claude-code", "codex-cli", "pi"]

# The transcript reader's name of each CLI.
_READERS: dict[SessionProvider, str] = {"claude-code": "claude", "codex-cli": "codex", "pi": "pi"}
# A chat gets the first user message and the newest messages after it, as in T3.
MAX_MESSAGES = 200
MAX_SESSIONS = 100
_MAX_FILES = 5_000
_MAX_FILE_BYTES = 512 * 1024 * 1024
_MAX_LINE_BYTES = 16 * 1024 * 1024
_MAX_LINES = 1_000_000
_MAX_TITLE = 100
# Claude Code cuts a longer folder name here and adds a hash that it does not document.
_CLAUDE_NAME_MAX = 200
# Codex keeps the name of the app that made a session; this is the name that Skynet's chats send.
_OWN_ORIGINATOR = "skynet"
_SYNTHETIC_MODEL = "<synthetic>"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.IGNORECASE)
_BLANK_START = re.compile(r"^\s*\n")
_CLAUDE_OUTPUT = re.compile(
    r"(?:<(local-command-stdout|local-command-stderr|local-command-caveat|bash-stdout|bash-stderr)>.*?</\1>\s*)+",
    re.DOTALL,
)
_CLAUDE_COMMAND = re.compile(r"(?:<command-(name|message|args)>.*?</command-\1>\s*)+", re.DOTALL)
_CLAUDE_COMMAND_NAME = re.compile(r"<command-name>([^<]*)</command-name>")
_CLAUDE_COMMAND_MESSAGE = re.compile(r"<command-message>([^<]*)</command-message>")
_CLAUDE_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
_CLAUDE_SHELL = re.compile(r"<bash-input>(.*)</bash-input>", re.DOTALL)
_CLAUDE_INTERRUPTED = re.compile(r"\[Request interrupted by user(?: for tool use)?\]")
_CLAUDE_PREAMBLE = re.compile(r"(?:\s*<(system-reminder|ide_opened_file|ide_selection)>.*?</\1>)+", re.DOTALL)
_CODEX_PREAMBLE = re.compile(
    r"(?:\s*(?:<(recommended_plugins|environment_context|user_instructions|INSTRUCTIONS|in-app-browser-context"
    r"|external_codex_apps_open_page|image|user_action)(?:\s[^>]*)?>.*?</\1>|# AGENTS\.md instructions\b[^\n]*"
    r"|## My request for Codex:))+",
    re.DOTALL,
)
_CODEX_SHELL = re.compile(r"\s*<user_shell_command>")
_PI_FILES = re.compile(r'(?:<file name="[^"\n]+">(?:\n.*?\n|\[Image[^<]*)?</file>(?:\n|$))+', re.DOTALL)
_PI_SKILL = re.compile(r'<skill name="([^"]+)" location="[^"]+">\n.*?\n</skill>(?:\n\n(.+))?', re.DOTALL)


@dataclass
class SessionMessage:
    """One message of a session.

    Attributes:
        role: Who wrote it.
        text: The visible text.
        at: The time of the message.
    """

    role: Literal["user", "assistant"]
    text: str
    at: datetime


@dataclass(frozen=True)
class CliSession:
    """One session of a CLI that can become a chat.

    Attributes:
        provider: The CLI.
        account: The account of the CLI that holds the session.
        id: The CLI's own id of the session.
        resume_id: What the CLI resumes the session by; Pi takes the path of the file.
        title: The session's name, or its first request; empty when it has none.
        model: The last model of the session, or ``None``.
        updated_at: The time of the last change.
        message_count: All the messages of the session; 0 for a listed ACP session, which is not read yet.
        messages: The first user message and the newest messages.
        can_delete: Whether the engine can ask the CLI to delete the session.
    """

    provider: str
    account: str
    id: str
    resume_id: str
    title: str
    model: str | None
    updated_at: datetime
    message_count: int
    messages: list[SessionMessage]
    can_delete: bool = False


@dataclass(frozen=True)
class _Candidate:
    """One transcript that belongs to the folder, before its messages are read.

    Attributes:
        provider: The CLI.
        account: The account that holds the file.
        id: The CLI's own id of the session.
        path: The transcript.
        changed: When the file last changed, in seconds.
    """

    provider: SessionProvider
    account: str
    id: str
    path: Path
    changed: float

    @property
    def resume_id(self) -> str:
        """Return what the CLI resumes this session by.

        Returns:
            The file's path for Pi, else the id.
        """
        return str(self.path) if self.provider == "pi" else self.id


@dataclass
class _Transcript:
    """The messages and names that a transcript gives while it is read.

    Attributes:
        fallback: The time of a message that has none.
        first: The first user message.
        recent: The newest messages.
        count: All the messages.
        request: The first request that can name the session.
        command: The first user message as typed, for a session with no other request.
        name: The name that the CLI or the user gave the session.
        model: The last model.
        foreign: Whether the transcript belongs to another folder.
    """

    fallback: datetime
    first: SessionMessage | None = None
    recent: deque[SessionMessage] = field(default_factory=lambda: deque(maxlen=MAX_MESSAGES))
    count: int = 0
    request: str = ""
    command: str = ""
    name: str = ""
    model: str | None = None
    foreign: bool = False

    def add(self, role: Literal["user", "assistant"], text: str, at: object, title: str = "") -> None:
        """Add a message.

        A CLI stores each part of an answer between two tool calls as its own message. Skynet keeps
        one message per turn, so the parts join.

        Args:
            role: Who wrote it.
            text: The visible text.
            at: The transcript's time of the message.
            title: The part of a user message that can name the session.
        """
        text = _storable(text)
        if not text.strip():
            return
        if role == "user":
            self.request = self.request or _title_line(title)
            self.command = self.command or _title_line(text)
        last = self.recent[-1] if self.recent else None
        if role == "assistant" and last is not None and last.role == "assistant":
            last.text = f"{last.text}\n\n{text}"
            return
        message = SessionMessage(role, text, _time(at) or self.fallback)
        if role == "user" and self.first is None:
            self.first = message
        self.recent.append(message)
        self.count += 1

    def messages(self) -> list[SessionMessage]:
        """Return the messages that a chat keeps, each later than the one before it.

        Returns:
            The first user message and the newest messages.
        """
        kept = list(self.recent)
        if self.first is not None and all(message is not self.first for message in kept):
            kept = [self.first, *kept[1 - MAX_MESSAGES :]]
        # A chat sorts its messages by time, and a transcript can give two of them the same one.
        for before, message in pairwise(kept):
            message.at = max(message.at, before.at + timedelta(microseconds=1))
        return kept


def list_sessions(
    folder: Path,
    taken: Container[tuple[str, str]],
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    only: Container[tuple[str, str, str]] | None = None,
) -> list[CliSession]:
    """List the sessions that Claude Code, Codex and Pi have for a folder.

    Args:
        folder: The resolved project folder.
        taken: ``(provider, resume id)`` of each session that Skynet has already.
        env: The environment variables; defaults to the ones that the CLIs of the chats get.
        home: The home folder; defaults to ``Path.home()``.
        only: ``(provider, account, id)`` of the sessions to read, or ``None`` for all.

    Returns:
        The sessions, newest first; at most :data:`MAX_SESSIONS` per CLI.
    """
    user_home = Path.home() if home is None else home
    found: list[CliSession] = []
    for provider in _READERS:
        candidates = _candidates(provider, folder, _environ(provider) if env is None else env, user_home)
        seen: set[str] = set()
        kept = 0
        for candidate in sorted(candidates, key=lambda each: each.changed, reverse=True):
            # A Codex thread that the user took back goes on in a new file with the same id.
            if candidate.id in seen:
                continue
            seen.add(candidate.id)
            if (provider, candidate.resume_id) in taken or (
                only is not None and (provider, candidate.account, candidate.id) not in only
            ):
                continue
            session = _read_session(candidate, folder)
            if session is None:
                continue
            found.append(session)
            kept += 1
            if kept == MAX_SESSIONS:
                break
    return sorted(found, key=lambda session: session.updated_at, reverse=True)


async def list_acp_sessions(
    provider: str, folder: Path, taken: Container[tuple[str, str]], only: Container[tuple[str, str, str]] | None = None
) -> list[CliSession]:
    """List the sessions that one ACP CLI has for a folder, in the CLI's first account.

    Each call starts the CLI, so call it only when the user asks for this CLI's sessions.

    Args:
        provider: The provider id of the CLI.
        folder: The resolved project folder.
        taken: ``(provider, resume id)`` of each session that Skynet has already.
        only: ``(provider, account, id)`` of the sessions to read, or ``None`` to list all without their messages.

    Returns:
        The sessions, newest first; none for a provider that does not speak ACP.

    Raises:
        AcpError: The CLI does not start, or cannot list or load its sessions.
    """
    factory = PROVIDERS.get(provider)
    agent = factory.create() if factory is not None else None
    if factory is None or not isinstance(agent, AcpChatProvider):
        return []
    found: list[CliSession] = []
    for row in await agent.list_sessions(folder, MAX_SESSIONS):
        if (provider, row.session_id) in taken or (only is not None and (provider, FIRST, row.session_id) not in only):
            continue
        updated_at = _time(row.updated_at) or datetime.now(UTC)
        transcript = _Transcript(updated_at)
        if only is not None:
            reader = factory.create()
            assert isinstance(reader, AcpChatProvider)
            for role, text in await reader.read_history(folder, row.session_id):
                transcript.add(role, text, None, text)
            if transcript.first is None:
                continue
        found.append(
            CliSession(
                provider=provider,
                account=FIRST,
                id=row.session_id,
                resume_id=row.session_id,
                title=_title_line(row.title) or transcript.request,
                model=None,
                updated_at=updated_at,
                message_count=transcript.count,
                messages=transcript.messages(),
            )
        )
    return sorted(found, key=lambda session: session.updated_at, reverse=True)


def _environ(provider: SessionProvider) -> dict[str, str]:
    """Return the variables that place a CLI's files, as its chats get them.

    Args:
        provider: The CLI.

    Returns:
        The variables.
    """
    environ = {**os.environ, **cli_folder_env("CLAUDE_CONFIG_DIR", "CODEX_HOME")}
    return {**environ, **cli_settings.known_env(provider)} if provider == "pi" else environ


def _candidates(provider: SessionProvider, folder: Path, env: Mapping[str, str], home: Path) -> Iterator[_Candidate]:
    """Find the transcripts of a folder in every account of a CLI.

    Args:
        provider: The CLI.
        folder: The resolved project folder.
        env: The environment variables.
        home: The home folder.

    Yields:
        The transcripts whose header names the folder. Claude Code has no header, so its files come unchecked.
    """
    try:
        ids = [account.id for account in accounts(provider)]
    except AccountError:
        ids = [FIRST]
    seen: set[Path] = set()
    for account in ids:
        for root in _account_roots(_READERS[provider], env, home, account):
            # Codex cannot resume an archived thread.
            if root in seen or root.name == "archived_sessions":
                continue
            seen.add(root)
            for path, changed in _files(provider, root, folder):
                session_id = path.stem if provider == "claude-code" else _header_id(provider, path, folder)
                if session_id is not None and (provider == "pi" or _UUID.fullmatch(session_id)):
                    yield _Candidate(provider, account, session_id, path, changed)


def _files(provider: SessionProvider, root: Path, folder: Path) -> list[tuple[Path, float]]:
    """List a CLI's transcripts that can belong to a folder, newest first.

    Args:
        provider: The CLI.
        root: The CLI's session folder.
        folder: The project folder.

    Returns:
        The files and the times they changed.
    """
    if provider == "claude-code":
        name = project_folder_name(folder)
        places = [root / name] if len(name) <= _CLAUDE_NAME_MAX else list(root.glob(f"{name[:_CLAUDE_NAME_MAX]}*"))
        # The folders below hold the transcripts of the subagents.
        paths = [path for place in places for path in place.glob("*.jsonl")]
        files = [(path, _changed(path)) for path in paths]
    else:
        accept: Callable[[str], bool] = _is_rollout if provider == "codex-cli" else _is_jsonl
        files = [(path, stat.st_mtime) for path, stat in _walk(root, accept, 0)]
    return sorted(files, key=lambda each: each[1], reverse=True)[:_MAX_FILES]


def _is_rollout(name: str) -> bool:
    """Tell whether a file name is a Codex transcript.

    Args:
        name: The file name.

    Returns:
        True for a transcript.
    """
    return name.startswith("rollout-") and name.endswith((".jsonl", ".jsonl.zst"))


def _is_jsonl(name: str) -> bool:
    """Tell whether a file name is a Pi transcript.

    Args:
        name: The file name.

    Returns:
        True for a transcript.
    """
    return name.endswith(".jsonl")


def _changed(path: Path) -> float:
    """Return when a file last changed.

    Args:
        path: The file.

    Returns:
        The time in seconds; 0 for a file that is gone.
    """
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def _header_id(provider: SessionProvider, path: Path, folder: Path) -> str | None:
    """Read the session id from a transcript's first line.

    Args:
        provider: Codex or Pi.
        path: The transcript.
        folder: The project folder.

    Returns:
        The id, or ``None`` for a session of another folder, a subagent or Skynet.
    """
    record = next(_records(path, 1), {})
    codex = provider == "codex-cli"
    header = _object(record.get("payload")) if codex else record
    if record.get("type") != ("session_meta" if codex else "session") or not _same_folder(header.get("cwd"), folder):
        return None
    source = _object(header.get("source"))
    if header.get("originator") == _OWN_ORIGINATOR or "subagent" in source or "subAgent" in source:
        return None
    return _text(header.get("id")) or _text(header.get("session_id")) or None


def _same_folder(cwd: object, folder: Path) -> bool:
    """Tell whether a transcript's folder is the project folder.

    Args:
        cwd: The transcript's folder.
        folder: The resolved project folder.

    Returns:
        True for the same folder, also through a link.
    """
    if not isinstance(cwd, str) or not cwd:
        return False
    return cwd == str(folder) or os.path.realpath(cwd) == str(folder)


def _records(path: Path, limit: int = _MAX_LINES) -> Iterator[dict[str, Any]]:
    """Read a transcript line by line.

    Args:
        path: The transcript.
        limit: The most lines to read.

    Yields:
        The JSON object of each good line. A read error ends the transcript.
    """
    try:
        with path.open("rb") as raw:
            if path.suffix == ".zst":
                with pa.input_stream(raw, compression="zstd") as stream:
                    yield from _objects(io.BufferedReader(stream), limit)
            else:
                yield from _objects(raw, limit)
    except OSError:
        return


def _objects(stream: io.BufferedIOBase, limit: int) -> Iterator[dict[str, Any]]:
    """Parse the lines of an open transcript.

    Args:
        stream: The transcript's bytes.
        limit: The most lines to read.

    Yields:
        The JSON object of each good line.
    """
    size = 0
    for _ in range(limit):
        line = stream.readline(_MAX_LINE_BYTES)
        size += len(line)
        if len(line) == _MAX_LINE_BYTES and not line.endswith(b"\n"):
            while (rest := stream.readline(_MAX_LINE_BYTES)) and size < _MAX_FILE_BYTES:
                size += len(rest)
                if rest.endswith(b"\n"):
                    break
            line = b"\n"
        # A compressed file can unpack to far more than its size on disk, so the limit counts the read bytes.
        if not line or size > _MAX_FILE_BYTES:
            return
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            yield value


def _read_session(candidate: _Candidate, folder: Path) -> CliSession | None:
    """Read the messages of a transcript.

    Args:
        candidate: The transcript.
        folder: The project folder.

    Returns:
        The session, or ``None`` when it holds no request or belongs to another folder.
    """
    changed = datetime.fromtimestamp(candidate.changed, UTC)
    transcript = _Transcript(changed)
    records = _records(candidate.path)
    if candidate.provider == "claude-code":
        _read_claude(records, transcript, folder)
    elif candidate.provider == "codex-cli":
        _read_codex(records, transcript)
        transcript.name = _codex_name(candidate)
    else:
        _read_pi(records, transcript)
    if transcript.foreign or transcript.first is None:
        return None
    return CliSession(
        provider=candidate.provider,
        account=candidate.account,
        id=candidate.id,
        resume_id=candidate.resume_id,
        title=_title_line(transcript.name) or transcript.request or transcript.command,
        model=transcript.model,
        updated_at=changed,
        message_count=transcript.count,
        messages=transcript.messages(),
    )


def _read_claude(records: Iterable[dict[str, Any]], transcript: _Transcript, folder: Path) -> None:
    """Read a Claude Code transcript.

    Args:
        records: The transcript's records.
        transcript: Gets the messages and names.
        folder: The project folder; two folders can share one folder name of the CLI.
    """
    custom = automatic = ""
    checked = answered = failed = False
    for record in records:
        if not checked and record.get("cwd"):
            checked = True
            if not _same_folder(record["cwd"], folder):
                transcript.foreign = True
                return
        attachment = _object(record.get("attachment"))
        if any(record.get(mark) is True for mark in ("isSidechain", "isMeta", "isCompactSummary")) or (
            attachment.get("isMeta") is True
        ):
            continue
        # An empty name takes the user's name back.
        if "customTitle" in record:
            custom = _claude_name(record["customTitle"])
        automatic = _claude_name(record.get("aiTitle")) or automatic
        message = _object(record.get("message"))
        if record.get("type") == "assistant":
            model = _text(message.get("model"))
            text = _content(message.get("content"))
            if text:
                failed = failed or model == _SYNTHETIC_MODEL
                answered = answered or model != _SYNTHETIC_MODEL
            if model and model != _SYNTHETIC_MODEL:
                transcript.model = model
            transcript.add("assistant", text, record.get("timestamp"))
        elif record.get("type") == "user":
            transcript.add("user", *_claude_user(_content(message.get("content")), record.get("timestamp")))
        elif (
            # Claude Code saves a message that the user sent during a turn like this.
            record.get("type") == "attachment"
            and attachment.get("type") == "queued_command"
            and attachment.get("commandMode") == "prompt"
        ):
            transcript.add("user", *_claude_user(_content(attachment.get("prompt")), record.get("timestamp")))
    transcript.name = custom or automatic
    # Only commands with no answer, such as ``/clear``, or only the CLI's own errors.
    if (not transcript.request and not answered) or (failed and not answered):
        transcript.first = None


def _claude_user(text: str, at: object) -> tuple[str, object, str]:
    """Return what the user typed in a Claude Code user record.

    The CLI also saves its own commands, their output and its notices as user records.

    Args:
        text: The record's text.
        at: The record's time.

    Returns:
        The text, the time, and the part that can name the session.
    """
    output = _CLAUDE_OUTPUT.match(text)
    if (
        (output is not None and output.end() == len(text))
        or text.startswith("<task-notification>")
        or (text.startswith("<bash-stdout>") and text.endswith(("</bash-stdout>", "</bash-stderr>")))
        or _CLAUDE_INTERRUPTED.fullmatch(text)
    ):
        return "", at, ""
    if shell := _CLAUDE_SHELL.fullmatch(text):
        return f"!{shell[1]}", at, ""
    if _CLAUDE_COMMAND.fullmatch(text):
        name = _CLAUDE_COMMAND_NAME.search(text)
        message = _CLAUDE_COMMAND_MESSAGE.search(text)
        args = _CLAUDE_COMMAND_ARGS.search(text)
        typed = (name[1].strip() if name else "") or f"/{message[1].strip() if message else ''}"
        given = args[1].strip() if args else ""
        return f"{typed} {given}".strip(), at, given
    return text, at, _CLAUDE_PREAMBLE.sub("", text[output.end() if output else 0 :], count=1)


def _claude_name(value: object) -> str:
    """Return a saved Claude Code title that is not the markup of a command.

    Args:
        value: The saved title.

    Returns:
        The title, or an empty text.
    """
    name = _text(value)
    return name if _claude_user(name, None)[0] == name else ""


def _read_codex(records: Iterable[dict[str, Any]], transcript: _Transcript) -> None:
    """Read a Codex transcript.

    Codex stores a request twice: as the model's input, together with the context that it adds, and as
    an event. The event is what the user typed, so the input counts only in a turn with no event.

    Args:
        records: The transcript's records.
        transcript: Gets the messages.
    """
    inputs: list[tuple[str, object]] = []
    typed = False

    def flush() -> None:
        """Add the inputs of a turn that had no event."""
        for text, at in inputs:
            request = _CODEX_PREAMBLE.sub("", text, count=1) if _CODEX_PREAMBLE.match(text) else text
            transcript.add("user", request.strip(), at, "" if _CODEX_SHELL.match(request) else request)
        inputs.clear()

    for record in records:
        payload = _object(record.get("payload"))
        kind = (record.get("type"), payload.get("type"))
        at = record.get("timestamp")
        if record.get("type") == "turn_context":
            transcript.model = _text(payload.get("model")) or transcript.model
        elif kind == ("event_msg", "user_message"):
            inputs.clear()
            typed = True
            text = _text(payload.get("message"))
            title = "" if _CODEX_SHELL.match(text) else _CODEX_PREAMBLE.sub("", text, count=1)
            transcript.add("user", text, at, title)
        elif kind == ("response_item", "message") and payload.get("role") == "user":
            if not typed and (text := _content(payload.get("content"))):
                inputs.append((text, at))
        elif kind == ("response_item", "message") and payload.get("role") == "assistant":
            flush()
            typed = False
            transcript.add("assistant", _content(payload.get("content")), at)
    flush()


def _codex_name(candidate: _Candidate) -> str:
    """Return the name that Codex keeps for a thread outside its transcript.

    Args:
        candidate: The transcript.

    Returns:
        The newest name, or an empty text.
    """
    sessions = next((parent for parent in candidate.path.parents if parent.name == "sessions"), None)
    if sessions is None:
        return ""
    name = ""
    for entry in _records(sessions.with_name("session_index.jsonl")):
        if entry.get("id") == candidate.id:
            name = _text(entry.get("thread_name")) or name
    return name


def _read_pi(records: Iterable[dict[str, Any]], transcript: _Transcript) -> None:
    """Read the active branch of a Pi transcript.

    Pi keeps the branches that the user left in the same file. The active one goes from the last
    entry up to the root.

    Args:
        records: The transcript's records.
        transcript: Gets the messages and the name.
    """
    entries: list[tuple[object, object, SessionMessage | None]] = []
    for record in records:
        if record.get("type") == "session":
            continue
        if record.get("type") == "session_info":
            transcript.name = _text(record.get("name"))
        message = _object(record.get("message")) if record.get("type") == "message" else {}
        role = message.get("role")
        text = _content(message.get("content")) if role in ("user", "assistant") else ""
        if role == "assistant" and (model := _text(message.get("model"))):
            provider = _text(message.get("provider"))
            transcript.model = f"{provider}/{model}" if provider else model
        kept = None
        if text and (role == "user" or role == "assistant"):
            kept = SessionMessage(role, text, _time(record.get("timestamp")) or transcript.fallback)
        entries.append((record.get("id"), record.get("parentId"), kept))
    branch = entries
    # The first version of the format has no ids and no branches.
    if entries and isinstance(entries[-1][0], str):
        by_id = {entry[0]: entry for entry in entries if isinstance(entry[0], str)}
        branch = []
        entry: tuple[object, object, SessionMessage | None] | None = entries[-1]
        while entry is not None and len(branch) < len(entries):
            branch.append(entry)
            entry = by_id.get(entry[1]) if isinstance(entry[1], str) else None
        branch.reverse()
    for _id, _parent, kept in branch:
        if kept is not None:
            transcript.add(kept.role, kept.text, kept.at, _pi_request(kept.text) if kept.role == "user" else "")


def _pi_request(text: str) -> str:
    """Return a Pi request without the files and the skill that Pi puts before it.

    Args:
        text: The user message.

    Returns:
        The request, or the skill's command when there is no other text.
    """
    files = _PI_FILES.match(text)
    request = text[files.end() :] if files else text
    skill = _PI_SKILL.fullmatch(request)
    return request if skill is None else (skill[2] or "").strip() or f"/skill:{skill[1]}"


def _content(content: object) -> str:
    """Return the visible text of a message's content.

    Args:
        content: A text or a list of blocks.

    Returns:
        The text without tool calls, tool results and thinking.
    """
    if isinstance(content, str):
        return _BLANK_START.sub("", content).rstrip()
    if not isinstance(content, list):
        return ""
    blocks = [block for block in content if isinstance(block, dict)]
    texts = [
        _BLANK_START.sub("", block["text"]).rstrip()
        for block in blocks
        if block.get("type") in ("text", "input_text", "output_text") and isinstance(block.get("text"), str)
    ]
    return "\n".join(text for text in texts if text)


def _title_line(text: str) -> str:
    """Return the first line of a text, short enough for a title.

    Args:
        text: The text.

    Returns:
        The line, or an empty text.
    """
    return _storable(text).strip().split("\n", 1)[0][:_MAX_TITLE].strip()


def _storable(text: str) -> str:
    """Drop the characters that the database refuses: NUL and half of a surrogate pair.

    Args:
        text: The text.

    Returns:
        The clean text.
    """
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def _time(value: object) -> datetime | None:
    """Parse a transcript's time.

    Args:
        value: An ISO time, or a time that is parsed already.

    Returns:
        The time with a zone, or ``None`` when it is not a time.
    """
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _object(value: object) -> dict[str, Any]:
    """Return a value when it is a JSON object.

    Args:
        value: The value.

    Returns:
        The object, or an empty one.
    """
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str:
    """Return a value when it is text.

    Args:
        value: The value.

    Returns:
        The stripped text, or an empty one.
    """
    return value.strip() if isinstance(value, str) else ""
