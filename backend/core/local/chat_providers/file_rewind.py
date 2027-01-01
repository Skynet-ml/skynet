"""Put a chat's files back to where they were before one of its messages, with the CLI's own restore.

Skynet changes no file itself. Claude Code restores its file checkpoints
(``claude -p --resume <session> --rewind-files <message>``, the command of the
Agent SDK's ``rewindFiles``), and OpenCode restores its snapshots with the
revert of the session. No other CLI has such a restore: Codex, for one, rolls
back only the conversation.
"""

from __future__ import annotations

import asyncio
import contextlib
import filecmp
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.local import cli_secrets, cli_settings
from core.local.chat_providers import claude, opencode
from core.local.chat_providers.kept_clis import record_cli, stop_cli
from core.local.claude_code import claude_env, cli_argv, find_claude
from core.platform_compat import new_group_kwargs

logger = logging.getLogger(__name__)

_RESTORE_SECONDS = 60.0
_STOP_GRACE_SECONDS = 2.0


class FileRestoreError(RuntimeError):
    """The CLI did not restore the files."""


@dataclass(frozen=True)
class RewindPoint:
    """The first message that a rewind removes, in the CLI session that ran it.

    ``dropped`` counts the session's turns from that message to the session's end.
    """

    provider_id: str
    session_id: str
    cwd: Path
    env: dict[str, str]
    dropped: int


def can_restore_files(point: RewindPoint) -> bool:
    """Tell whether the CLI has files to put back for a rewind. Reads only what the CLI stored and starts nothing.

    Args:
        point: The rewind.

    Returns:
        True when the CLI's own restore would have something to do.
    """
    if point.dropped < 1 or not point.cwd.is_dir():
        return False
    try:
        if point.provider_id == claude.PROVIDER_ID:
            return _claude_checkpoint(point) is not None
        if point.provider_id == opencode.PROVIDER_ID:
            return _opencode_changed(point)
    except cli_secrets.UnreadableSecretError:
        # The CLI cannot start for the restore either.
        return False
    return False


async def restore_files(point: RewindPoint) -> None:
    """Let the CLI put the files back to where they were before the rewind's first removed message.

    Args:
        point: The rewind.

    Raises:
        FileRestoreError: When the CLI cannot restore them, fails or takes too long.
    """
    try:
        await asyncio.to_thread(cli_settings.user_env, point.provider_id)
    except cli_secrets.UnreadableSecretError as exc:
        raise FileRestoreError(str(exc)) from None
    try:
        async with asyncio.timeout(_RESTORE_SECONDS):
            if point.provider_id == claude.PROVIDER_ID:
                await _restore_claude(point)
            elif point.provider_id == opencode.PROVIDER_ID:
                await _restore_opencode(point)
            else:
                raise FileRestoreError(f"{point.provider_id} cannot restore files")
    except TimeoutError as exc:
        raise FileRestoreError(f"{point.provider_id} did not restore the files in time") from exc


def _claude_chain(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the messages of a Claude Code session's current branch.

    Args:
        rows: The transcript's lines, in file order.

    Returns:
        The rows from the first message to the last, without the branches that earlier rewinds left.
    """
    by_uuid = {row["uuid"]: row for row in rows if isinstance(row.get("uuid"), str)}
    tip = next((row for row in reversed(rows) if isinstance(row.get("uuid"), str) and not row.get("isSidechain")), None)
    chain: dict[str, dict[str, Any]] = {}
    while tip is not None and tip["uuid"] not in chain:
        chain[tip["uuid"]] = tip
        parent = tip.get("parentUuid")
        tip = by_uuid.get(parent) if isinstance(parent, str) else None
    return list(reversed(chain.values()))


def _claude_checkpoint(point: RewindPoint) -> str | None:
    """Find the file checkpoint of the first removed message, when a restore of it would change a file.

    Args:
        point: The rewind.

    Returns:
        The message id that ``--rewind-files`` takes, or ``None`` when there is nothing to restore.
    """
    env = claude_env() | point.env
    path = claude._transcript_path(env, point.session_id, point.cwd)
    if path is None:
        return None
    rows = claude._read_transcript(path)
    chain = _claude_chain(rows)
    prompts = [row["uuid"] for row in chain if claude._is_prompt_row(row)]
    if len(prompts) < point.dropped:
        return None
    message = prompts[-point.dropped]
    present = {row["uuid"] for row in chain}
    first: dict[str, dict[str, Any]] = {}
    wanted: dict[str, dict[str, Any]] | None = None
    for row in rows:
        backups: dict[str, dict[str, Any]]
        if row.get("type") == "file-history-snapshot":
            snapshot = row.get("snapshot") or {}
            owner, backups = row.get("messageId"), snapshot.get("trackedFileBackups") or {}
        elif row.get("type") == "file-history-delta":
            owner, backups = row.get("snapshotMessageId"), {str(row.get("trackingPath")): row.get("backup") or {}}
        else:
            continue
        if owner not in present:
            continue
        for name, backup in backups.items():
            first.setdefault(name, backup)
        if owner == message:
            whole = row["type"] == "file-history-snapshot"
            wanted = backups if whole or wanted is None else wanted | backups
    if wanted is None:
        return None
    folder = claude._config_dir(env) / "file-history" / point.session_id
    changed = any(_backup_differs(folder, point.cwd, name, wanted.get(name, backup)) for name, backup in first.items())
    return message if changed else None


def _backup_differs(folder: Path, cwd: Path, name: str, backup: dict[str, Any]) -> bool:
    """Tell whether a file is not as one of Claude Code's backups holds it.

    Args:
        folder: The session's backups.
        cwd: The session's folder; Claude Code names a file inside it by its relative path.
        name: The file's path.
        backup: The backup's record; one with no file name says that the file did not exist.

    Returns:
        True when a restore would change the file; False when its backup is gone.
    """
    target = cwd / name
    stored = backup.get("backupFileName")
    try:
        if stored is None:
            return "backupFileName" in backup and target.exists()
        saved = folder / stored
        return saved.is_file() and (not target.is_file() or not filecmp.cmp(saved, target, shallow=False))
    except OSError:
        return False


async def _restore_claude(point: RewindPoint) -> None:
    """Run Claude Code's own file rewind.

    Args:
        point: The rewind.

    Raises:
        FileRestoreError: When there is no checkpoint, or the command fails.
    """
    binary = await asyncio.to_thread(find_claude)
    message = await asyncio.to_thread(_claude_checkpoint, point)
    if binary is None or message is None:
        raise FileRestoreError("Claude Code has no file checkpoint for this message")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            "-p",
            "--resume",
            point.session_id,
            "--rewind-files",
            message,
            cwd=str(point.cwd),
            env=claude_env() | claude.FILE_CHECKPOINTS | point.env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **new_group_kwargs(),
        )
    except OSError as exc:
        raise FileRestoreError("Claude Code did not start") from exc
    record_cli(proc)
    try:
        output, _ = await proc.communicate()
    finally:
        await stop_cli(proc, _STOP_GRACE_SECONDS)
    if proc.returncode != 0:
        # The text can name the user's files, so it stays in the local log.
        logger.warning("Claude Code did not rewind the files: %s", output.decode(errors="replace")[-500:])
        raise FileRestoreError("Claude Code did not restore the files")


def _opencode_database(env: dict[str, str]) -> Path | None:
    """Return the database where OpenCode keeps its sessions.

    Args:
        env: The CLI's environment.

    Returns:
        The file, or ``None`` when it does not exist.
    """
    data = Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME") or Path.home()) / ".local" / "share") / "opencode"
    path = data / (env.get("OPENCODE_DB") or "opencode.db")
    return path if path.is_file() else None


def _opencode_changed(point: RewindPoint) -> bool:
    """Tell whether OpenCode's snapshots hold file changes of the removed turns.

    Args:
        point: The rewind.

    Returns:
        True when a removed turn changed a file. False when the user runs the server: its folders and
        data can be on another computer.
    """
    if "XDG_DATA_HOME" not in point.env and cli_settings.value_for(opencode.PROVIDER_ID, "serverUrl"):
        return False
    path = _opencode_database(opencode.opencode_env("", point.env))
    if path is None:
        return False
    try:
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.1)) as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "session_message" in tables:
                rows = connection.execute(
                    "SELECT type = 'user', json_array_length(data, '$.snapshot.files') FROM session_message "
                    "WHERE session_id = ? ORDER BY seq DESC",
                    (point.session_id,),
                ).fetchall()
                if rows:
                    return _changed_since([(bool(user), bool(files)) for user, files in rows], point.dropped)
            if not {"message", "part"} <= tables:
                return False
            return _changed_since(_opencode_v1_messages(connection, point.session_id), point.dropped)
    except (sqlite3.Error, ValueError):
        logger.warning("Could not read the OpenCode session", exc_info=True)
        return False


def _opencode_v1_messages(connection: sqlite3.Connection, session_id: str) -> list[tuple[bool, bool]]:
    """Read the messages of an OpenCode 1 session.

    Args:
        connection: The open database.
        session_id: The session.

    Returns:
        For each message, newest first: whether the user typed it, and whether it changed files.
    """
    entries: dict[str, dict[str, Any]] = {}
    patched: set[str] = set()
    for message, role, kind, synthetic, files in connection.execute(
        "SELECT m.id, json_extract(m.data, '$.role'), json_extract(p.data, '$.type'), "
        "json_extract(p.data, '$.synthetic'), json_array_length(p.data, '$.files') "
        "FROM message m LEFT JOIN part p ON p.message_id = m.id WHERE m.session_id = ? ORDER BY m.id DESC",
        (session_id,),
    ):
        entry = entries.setdefault(message, {"info": {"role": role}, "parts": []})
        if kind is not None:
            entry["parts"].append({"type": kind, "synthetic": bool(synthetic)})
        if kind == "patch" and files:
            patched.add(message)
    return [(opencode._typed_user_message(entry), message in patched) for message, entry in entries.items()]


def _changed_since(messages: list[tuple[bool, bool]], dropped: int) -> bool:
    """Tell whether one of the last turns changed a file.

    Args:
        messages: For each message, newest first: whether it starts a turn, and whether it changed files.
        dropped: How many of the last turns to look at.

    Returns:
        True when one did; False also when the session has fewer turns.
    """
    changed = False
    for starts, files in messages:
        changed = changed or files
        dropped -= starts
        if not dropped:
            return changed
    return False


async def _restore_opencode(point: RewindPoint) -> None:
    """Revert an OpenCode session to its first removed message, which restores the files from its snapshots.

    The session keeps the messages behind the revert, so the next turn still finds the place where it
    forks the session.

    Args:
        point: The rewind.

    Raises:
        FileRestoreError: When the server does not start or refuses the revert.
    """
    session = opencode.OpenCodeSession()
    base = f"session/{point.session_id}"
    try:
        await session._start(point.cwd, point.env)
        if session._v2:
            message = await session._v2._boundary(point.session_id, point.dropped)
            await session._call("POST", f"/api/{base}/revert/stage", {"messageID": message, "files": True})
            return
        messages = await session._call("GET", f"/{base}/message") or []
        turns = [str(entry["info"]["id"]) for entry in messages if opencode._typed_user_message(entry)]
        if len(turns) < point.dropped:
            raise FileRestoreError("OpenCode no longer has this message")
        await session._call("POST", f"/{base}/revert", {"messageID": turns[-point.dropped]})
    except (opencode.OpenCodeError, OSError, ValueError, KeyError) as exc:
        logger.warning("OpenCode did not revert the files", exc_info=True)
        raise FileRestoreError("OpenCode did not restore the files") from exc
    finally:
        await session.close()
