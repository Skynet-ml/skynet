"""Hold the closed list of messages between a paired phone and this computer.

:data:`COMMANDS` is the one table of what a phone may ask. The limits, the relay
and the handlers import it, so no other module keeps its own list.
:class:`ComputerChannel` reads signed commands from a session and makes the
results and signed events for the phone. The module has no network, database or
clock. ``contracts/remote-control/README.md`` holds the protocol, and the Swift
package reads the same vectors.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol

from cryptography.hazmat.primitives.asymmetric import ec

from .pairing import (
    SIGNATURE_BYTES,
    PairedPhone,
    RemoteControlError,
    _json_integer,
    _malformed,
    _unique_object,
    canonical,
    computer_id_for,
    decode_wire,
    encode_wire,
    public_key_bytes,
    read_exact,
    read_integer,
    sign,
    to_base64,
    verify_signature,
)
from .session import Session

COMMAND_ID_BYTES = 16
COMMAND_MILLISECONDS = 60_000
# The clock of the computer can be set back a little during a session.
_CLOCK_SLACK_MILLISECONDS = 5_000
MAX_APPROVAL_CHARACTERS = 20_000
MAX_SNAPSHOT_MESSAGES = 50
# A phone that missed more than this gets a snapshot and no replay.
MAX_REPLAY_EVENTS = 500
MAX_REPLAY_BYTES = 512 * 1024
# The relay and the direct port take at most 256 KB for one encrypted text.
MAX_WIRE_BYTES = 256 * 1024
# What fits into it before the encryption: base64 adds a third, and the readable header needs up to 1 KB.
MAX_PLAINTEXT_BYTES = 190 * 1024
# The real limit of a command. The limits of single texts in the table do not add up to it.
MAX_COMMAND_BODY_BYTES = 188 * 1024
FILE_PART_BYTES = 128 * 1024
MAX_PARTS = 64
_PART_HEADER_BYTES = 8
_MAX_LONG_TEXT = MAX_PARTS * MAX_PLAINTEXT_BYTES

DEVICE_KEY = "device"
COMMAND_KEY = "command"
# The one command that asks the log and not a handler. No limit of the computer holds for it.
STATUS = "command.status"
# Optional fields that a later app adds inside one protocol version. ``remote.ready`` lists their names, and a phone
# sends such a field only when its name is there. The computer still refuses every field that it does not know.
FEATURES: tuple[str, ...] = ()
# How the relay counts a command: parts of a file and terminal input come many at a time.
RATE_COMMANDS = "commands"
RATE_PARTS = "parts"


class Code(StrEnum):
    """Every code that one side can give to the other or raise. Swift has the same list."""

    OK = "ok"
    # Pairing and session.
    MALFORMED = "malformed"
    TOO_LARGE = "too_large"
    BAD_CODE = "bad_code"
    BAD_KEY = "bad_key"
    BAD_MAC = "bad_mac"
    BAD_COMMITMENT = "bad_commitment"
    BAD_SIGNATURE = "bad_signature"
    BAD_MESSAGE = "bad_message"
    WRONG_ACCOUNT = "wrong_account"
    WRONG_COMPUTER = "wrong_computer"
    WRONG_PHONE = "wrong_phone"
    WRONG_SESSION = "wrong_session"
    WRONG_STATE = "wrong_state"
    REUSED_KEY = "reused_key"
    REPLAYED = "replayed"
    REFUSED = "refused"
    DIGITS_NOT_CONFIRMED = "digits_not_confirmed"
    EXPIRED = "expired"
    CLOSED = "closed"
    SESSION_FULL = "session_full"
    USED = "used"
    TOO_MANY_TRIES = "too_many_tries"
    REMOVED = "removed"
    UPDATE_PHONE = "update_phone"
    UPDATE_COMPUTER = "update_computer"
    # Commands, results and events.
    UNKNOWN_COMMAND = "unknown_command"
    WRONG_KEY = "wrong_key"
    BAD_EXPIRY = "bad_expiry"
    COMMAND_CHANGED = "command_changed"
    IN_PROGRESS = "in_progress"
    RESULT_UNKNOWN = "result_unknown"
    REQUEST_CHANGED = "request_changed"
    NOT_WAITING = "not_waiting"
    TOO_LARGE_TO_SHOW = "too_large_to_show"
    EVENTS_MISSING = "events_missing"
    NOT_ALLOWED = "not_allowed"
    NOT_SUPPORTED = "not_supported"
    # On the direct route, when the computer has no fresh list of removed phones from the server. With the reason
    # ``consent``, when only the server can check the AI consent of this command.
    SERVER_NEEDED = "server_needed"
    NOT_FOUND = "not_found"
    FAILED = "failed"


# The short codes in ``reason`` that a phone has a text or an action for. A handler can have more. A reason and its
# message never have the output of Git or of another program.
REASONS: dict[str, tuple[str, ...]] = {
    "chats": ("turn_running", "other_turn", "already_started"),
    "changes": ("private",),
    "tasks": ("cannot_stop", "not_confirmed"),
    "files": ("private", "not_found", "unreadable", "changed", "invalid"),
    "terminal": (
        "app_quits",
        "bad_input",
        "bad_size",
        "busy",
        "ended",
        "input_too_large",
        "locked",
        "not_found",
        "not_started",
        "other_shell",
        "too_many",
    ),
    "git": (
        "agent_works",
        "bad_branch_name",
        "bad_message",
        "branch_exists",
        "branch_in_use",
        "branch_not_found",
        "changed",
        "conflicts",
        "default_branch",
        "detached",
        "drafts_not_supported",
        "file_refused",
        "fork_not_supported",
        "git_failed",
        "git_missing",
        "git_too_old",
        "github_cli_missing",
        "hook_failed",
        "hook_timeout",
        "hooks_changed",
        "host_unreachable",
        "merge_in_progress",
        "no_identity",
        "no_remote",
        "no_remote_branch",
        "not_fast_forward",
        "not_on_github",
        "not_pushed",
        "not_repository",
        "not_repository_root",
        "not_signed_in",
        "nothing_to_commit",
        "private_file",
        "pull_request_exists",
        "pull_request_failed",
        "push_refused",
        "rebase_in_progress",
        "rejected",
        "repository_busy",
        "same_branch",
        "signing_failed",
        "timed_out",
        "too_large",
        "unborn_branch",
        "unsupported_remote",
        "unsupported_repository",
    ),
}


# These are JSON Schema objects. ``_check`` knows only the words that are used here.

Schema = dict[str, Any]


def _object(required: Mapping[str, Schema], optional: Mapping[str, Schema] | None = None) -> Schema:
    """Describe an object that refuses every other field.

    Args:
        required: Fields that must be there.
        optional: Fields that can be absent.

    Returns:
        The schema.
    """
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": {**required, **(optional or {})},
    }


def _text(most: int, least: int = 0) -> Schema:
    """Describe text with a length in Unicode code points.

    Args:
        most: The highest length.
        least: The lowest length.

    Returns:
        The schema.
    """
    return {"type": "string", "minLength": least, "maxLength": most}


def _pattern(pattern: str) -> Schema:
    """Describe text with a strict form.

    Args:
        pattern: A regular expression for the whole text.

    Returns:
        The schema.
    """
    # In Python, ``$`` alone also matches before a line feed at the end.
    return {"type": "string", "pattern": rf"^{pattern}(?!\n)$"}


def _one_of(*values: str) -> Schema:
    """Describe one of a few fixed words.

    Args:
        *values: The words.

    Returns:
        The schema.
    """
    return {"type": "string", "enum": list(values)}


def _list(item: Schema, most: int, least: int = 0) -> Schema:
    """Describe a list.

    Args:
        item: The schema of each item.
        most: The highest number of items.
        least: The lowest number of items.

    Returns:
        The schema.
    """
    return {"type": "array", "items": item, "minItems": least, "maxItems": most}


def _integer(most: int, least: int = 0) -> Schema:
    """Describe a whole number.

    Args:
        most: The highest number.
        least: The lowest number.

    Returns:
        The schema.
    """
    return {"type": "integer", "minimum": least, "maximum": most}


BOOL: Schema = {"type": "boolean"}
COUNT = _integer(2**53 - 1)
# An id of a chat, turn, call or event, as the computer made it.
ID = _pattern(r"[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,199}")
# An id of a task, as its CLI made it: some have a slash for work below other work, or the parts of a model's call id.
# It only finds a row of the chat, and never a file.
TASK_ID = _pattern(r"[A-Za-z0-9_:-][A-Za-z0-9_.:|/+=-]{0,199}")
# An id of a folder, account, saved key or remote. It has no sign that a path or an email address needs.
OPAQUE_ID = _pattern(r"[A-Za-z0-9_-]{1,64}")
HASH = _pattern(r"[A-Za-z0-9_-]{43}")
HEX_HASH = _pattern(r"[0-9a-f]{64}")
COMMIT = _pattern(r"([0-9a-f]{40}|[0-9a-f]{64})")
# The patterns are in the published schema, so they have only escapes that Python and JavaScript with the flag ``u``
# read in the same way. JSON Schema tells its readers to use that flag.
_WINDOWS_DEVICE = (
    r"(?:[Cc][Oo][Nn]|[Pp][Rr][Nn]|[Aa][Uu][Xx]|[Nn][Uu][Ll]|[Cc][Oo][Nn][Ii][Nn]\$|[Cc][Oo][Nn][Oo][Uu][Tt]\$"
    r"|(?:[Cc][Oo][Mm]|[Ll][Pp][Tt])[0-9\u00b9\u00b2\u00b3])"
)
# A place inside the project: no start at a root, drive or home folder, no backslash. No step ends with a dot or a
# space, which also refuses ``.`` and ``..``: Windows drops them from a name. No step is a device name of Windows.
_STEP = r"[^/\\:\x00-\x1f\x7f]*[^/\\:\x00-\x1f\x7f .]"
PROJECT_PATH: Schema = {
    **_pattern(rf"(?!~)(?!(?:[^/]*/)*{_WINDOWS_DEVICE} *(?:[./]|$)){_STEP}(?:/{_STEP})*"),
    "maxLength": 1024,
}
# A file that a chat changed. It only finds the chat's own record of the edits and opens no file, so it can also have a
# name that is not safe on each system, such as ``aux.c``. It has no start at the root and no step ``.`` or ``..``.
CHANGED_PATH: Schema = {
    **_pattern(r"(?!/)(?!(?:[^/]*/)*\.\.?(?:/|$))[^\x00]*[^\x00\n]"),
    "maxLength": 4096,
}
# A name for a new file, which is safe on each system: no separator, colon, control, format or blank character, no
# space or dot at the end, and no device name of Windows.
FILE_NAME: Schema = {
    **_pattern(
        rf"(?! )(?!{_WINDOWS_DEVICE} *(?:\.|$))"
        r"[^/\\:*?\x22<>|\x00-\x1f\x7f-\xa0\xad\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f\u2000-\u200f"
        r"\u2028-\u202f\u205f-\u206f\u2800\u3000\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb"
        # The characters themselves: the two languages write this escape in different ways.
        "\U000e0000-\U000e01ef]+"
        r"(?<![ .])"
    ),
    "maxLength": 255,
}
BRANCH = _pattern(r"(?![-/])(?![^\x00]*(\.\.|//|@\{))[^\x00-\x20\x7f~^:?*\[\\]{1,255}")
MODEL = _pattern(r"[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,199}")
# A short code, such as why a file is blocked or why a terminal ended.
WORD = _pattern(r"[a-z_]{1,64}")
EFFORT = _pattern(r"[a-z]{1,16}")
LANGUAGE = _pattern(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*")
TIME_ZONE = _pattern(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*")
MEDIA_TYPE = _pattern(r"[a-z0-9.+-]{1,64}/[a-z0-9.+-]{1,64}")
BASE64 = _pattern(r"[A-Za-z0-9_-]*")
FILE_PART = {**BASE64, "maxLength": (FILE_PART_BYTES * 4 + 2) // 3}
# A place in a long list, as the computer made it.
PAGE_MARK = {**BASE64, "minLength": 1, "maxLength": 1024}
MODE = _one_of("supervised", "auto_accept_edits", "auto", "full_access")
NAME = _text(256)
SHOWN = _text(4096)
# The address of a Git remote with no user part, because that part can be a token.
REMOTE_ADDRESS = _pattern(r"(?![^\x00]*:/{2,}[^/]*@)[^\x00-\x1f\x7f]{1,2048}")
MESSAGE_TEXT = _text(100_000, 1)
CHOICE = _one_of("accept", "accept_for_session", "decline", "cancel")
# JSON of another contract. This module carries the text and never reads it.
OPAQUE_JSON = _text(_MAX_LONG_TEXT, 2)

GROUPS = (
    "chats",
    "new_chat",
    "controls",
    "changes",
    "tasks",
    "attachments",
    "terminal",
    "files",
    "git",
    "route",
)

LIMITS = _object(
    {
        "all_chats": BOOL,
        "folders": _list(_object({"folder_id": OPAQUE_ID, "name": NAME}), 200),
        "highest_mode": MODE,
        "groups": _list(
            _object({"group": _one_of(*GROUPS), "state": _one_of("allowed", "off", "not_built")}), len(GROUPS)
        ),
        "session_approval": BOOL,
    }
)
READY = _object({"time": COUNT, "app_version": NAME, "limits": LIMITS, "features": _list(WORD, 100)})

# The way from the approved folder to the folder of the chat. It is empty when they are the same folder. An older
# computer does not send it.
_FOLDER_PATH: Schema = {**PROJECT_PATH, "pattern": rf"^(?!\n)$|{PROJECT_PATH['pattern']}"}
CHAT = _object(
    {
        "chat_id": ID,
        "title": NAME,
        "state": _one_of("idle", "working", "needs_you", "done", "failed"),
        "updated_at": COUNT,
    },
    {"folder_id": OPAQUE_ID, "folder_name": NAME, "folder_path": _FOLDER_PATH, "model": MODEL, "model_label": NAME},
)
_SUBAGENT: dict[str, Schema] = {"subagent": _object({"id": TASK_ID, "name": NAME})}
APPROVAL = _object(
    {
        "turn_id": ID,
        "call_id": ID,
        "kind": _one_of("command", "file_change", "file_read", "mcp_tool", "other"),
        "tool": NAME,
        "title": _text(MAX_APPROVAL_CHARACTERS),
        "detail": _text(MAX_APPROVAL_CHARACTERS),
        "reason": _text(MAX_APPROVAL_CHARACTERS),
        # The exact text that the phone shows and that both sides hash.
        "arguments": _text(MAX_APPROVAL_CHARACTERS),
        "folder_id": _pattern(r"[A-Za-z0-9_-]{0,64}"),
        "folder_name": NAME,
        "choices": _list(CHOICE, 4, 1),
        "session_warning": SHOWN,
        "complete": BOOL,
    },
    # What ``accept_for_session`` allows: only the same action again, or every action of its kind. The hash does not
    # cover it, because the computer finds it again from the request.
    {**_SUBAGENT, "session_reach": _one_of("action", "kind")},
)
QUESTIONS = _object(
    {
        "turn_id": ID,
        "call_id": ID,
        "questions": _list(
            _object(
                {
                    "question_id": _text(20_000, 1),
                    "question": _text(20_000),
                    "header": SHOWN,
                    "options": _list(_object({"label": _text(20_000), "description": _text(20_000)}), 100),
                    "multi_select": BOOL,
                    "optional": BOOL,
                    "skippable": BOOL,
                    "confirm": BOOL,
                    "link": SHOWN,
                }
            ),
            50,
            1,
        ),
    },
    _SUBAGENT,
)
# All messages that wait for the end of a turn. A held queue starts nothing until the person says so.
QUEUE = _object(
    {
        "held": BOOL,
        "messages": _list(
            _object(
                {
                    "queued_message_id": ID,
                    "text": MESSAGE_TEXT,
                    "media_names": _list(NAME, 10),
                    # The settings of the moment when the person sent it.
                    "permission_mode": MODE,
                    "plan_mode": BOOL,
                    "queued_at": COUNT,
                },
                # ``from_device`` is absent for the desk. ``problem`` says why the message could not start.
                {"model": MODEL, "from_device": NAME, "problem": WORD},
            ),
            50,
        ),
    }
)
MAX_PLAN_CHARACTERS = 100_000
# A phone cannot approve a plan that is not ``complete``, because the person did not see all of it.
PLAN = _object({"turn_id": ID, "plan_id": ID, "text": _text(MAX_PLAN_CHARACTERS), "complete": BOOL})
SNAPSHOT = _object(
    {
        "chat": CHAT,
        "log_id": ID,
        "messages": _list(_object({"message_id": ID, "data": OPAQUE_JSON}), MAX_SNAPSHOT_MESSAGES),
        "has_older": BOOL,
        "approvals": _list(APPROVAL, 50),
        "questions": _list(QUESTIONS, 50),
        "queue": QUEUE,
        "permission_mode": MODE,
        "plan_mode": BOOL,
        "fast": BOOL,
    },
    {
        "last_event_id": ID,
        "turn": _object({"turn_id": ID, "started_at": COUNT, "data": OPAQUE_JSON}),
        # The last turn, when the app stopped before its end.
        "ended": _object({"turn_id": ID, "state": _one_of("lost"), "reason": _one_of("app_restarted")}),
        "plan": PLAN,
        "effort": EFFORT,
    },
)
CHAT_LIST = _object({"chats": _list(CHAT, 200), "last_event_id": ID}, {"next_cursor": ID})
TERMINAL_STATE = _object(
    {"terminal_id": ID, "shell_id": ID, "folder_name": NAME, "columns": COUNT, "rows": COUNT, "locked": BOOL},
    {"ended": WORD, "exit_code": _integer(2**32, -(2**31))},
)
# ``position`` counts code points from the start of the terminal to the end of ``data``. ``skipped`` code points
# before ``data`` are gone.
TERMINAL_OUTPUT: dict[str, Schema] = {
    "terminal_id": ID,
    # Another shell in the same terminal has another id, and its positions start again.
    "shell_id": ID,
    "position": COUNT,
    "data": _text(_MAX_LONG_TEXT),
    "skipped": COUNT,
}
# After a gap: the modes that programs set before ``data``, as control characters for the view.
_TERMINAL_MODES: dict[str, Schema] = {"modes": _text(1024)}
GIT_STATUS = _object(
    {
        "folder_id": OPAQUE_ID,
        "folder_name": NAME,
        "on_default_branch": BOOL,
        "remote_key": OPAQUE_ID,
        "on_github": BOOL,
        "agent_works": BOOL,
        "files": _list(
            _object(
                {
                    "path": SHOWN,
                    "change": _one_of("added", "modified", "deleted", "renamed"),
                    "private": BOOL,
                    "staged": BOOL,
                },
                {"old_path": SHOWN, "hash": HEX_HASH, "size": COUNT, "blocked": WORD},
            ),
            500,
        ),
        "truncated": BOOL,
    },
    {
        # The way from the approved folder to the repository, whose paths ``files`` has.
        "folder_path": _FOLDER_PATH,
        "branch": SHOWN,
        "default_branch": SHOWN,
        "commit": COMMIT,
        "ahead": COUNT,
        "behind": COUNT,
        "remote_address": REMOTE_ADDRESS,
        "problem": WORD,
    },
)
PULL_REQUEST: dict[str, Schema] = {"number": COUNT, "url": SHOWN, "draft": BOOL}
MODELS = _list(
    _object(
        {
            "model": MODEL,
            "label": NAME,
            "paid_by": _one_of("cli_plan", "skynet_credit", "own_key"),
            "efforts": _list(EFFORT, 16),
            "fast": BOOL,
            "permission_modes": _list(MODE, 4),
            "plan_mode": BOOL,
        },
        # ``key_id`` names the saved key that pays, for ``own_key``.
        {"cli_id": ID, "default_effort": EFFORT, "key_id": OPAQUE_ID, "images": BOOL},
    ),
    2000,
)
CAPABILITIES = _object(
    {
        "computer": _object(
            {
                "computer_id": OPAQUE_ID,
                "name": NAME,
                "platform": _one_of("macos", "windows", "linux"),
                "app_version": NAME,
                "sandbox": _one_of("on", "off", "unknown"),
            }
        ),
        "clis": _list(
            _object(
                {
                    "cli_id": ID,
                    "name": NAME,
                    "installed": BOOL,
                    "enabled": BOOL,
                    "signed_in": _one_of("yes", "no", "unknown"),
                    # What a text into the running turn does there.
                    "steer": _one_of("into_turn", "stops_tool", "none"),
                }
            ),
            100,
        ),
        "models": MODELS,
        "models_state": _one_of("ready", "loading", "unknown"),
        "accounts": _list(
            _object(
                {
                    "account_id": OPAQUE_ID,
                    "cli_id": ID,
                    "name": NAME,
                    "default": BOOL,
                    "paused": BOOL,
                    "quota": _one_of("ok", "low", "used_up", "unknown"),
                },
                # When the account can work again, in milliseconds since 1970.
                {"paused_until": COUNT},
            ),
            200,
        ),
        "saved_keys": _list(
            _object(
                {
                    "key_id": OPAQUE_ID,
                    "label": NAME,
                    "provider": NAME,
                    "last4": _text(4),
                    "state": _one_of("ok", "refused", "unknown"),
                }
            ),
            200,
        ),
        "repositories": _list(
            _object(
                {"repository_id": OPAQUE_ID, "name": NAME, "branches": _list(SHOWN, 1000)}, {"default_branch": SHOWN}
            ),
            1000,
        ),
        "limits": LIMITS,
    },
    {"default_model": MODEL, "default_permission_mode": MODE},
)
# The choices of one chat now, and what the person can change them to.
CONTROLS = _object(
    {"permission_mode": MODE, "plan_mode": BOOL, "fast": BOOL, "models": MODELS},
    {"model": MODEL, "effort": EFFORT, "account_id": OPAQUE_ID, "plan": PLAN},
)


EMPTY = _object({})


@dataclass(frozen=True)
class CommandSpec:
    """What one command needs. ``ids`` must be there, and ``optional_ids`` can be.

    ``group`` is empty for :data:`STATUS`, which works under every limit.
    """

    group: str
    key: str
    ids: tuple[str, ...]
    optional_ids: tuple[str, ...]
    body: Schema
    result: Schema
    # Starts or continues work, so the mode limit of the computer holds for it.
    work: bool
    # Sends new content to a model, so the server first checks the AI consent.
    consent: bool
    rate: str = RATE_COMMANDS


def _device(
    ids: str = "", body: Schema = EMPTY, result: Schema = EMPTY, *, may: str = "", rate: str = RATE_COMMANDS
) -> CommandSpec:
    """Describe a command that the device key signs with no question.

    Args:
        ids: The ids that it needs.
        body: The schema of its body.
        result: The schema of a good result.
        may: The ids that it can have.
        rate: How the relay counts it.

    Returns:
        The entry. The table sets its group.
    """
    return CommandSpec("", DEVICE_KEY, tuple(ids.split()), tuple(may.split()), body, result, False, False, rate)


def _person(
    ids: str = "",
    body: Schema = EMPTY,
    result: Schema = EMPTY,
    *,
    may: str = "",
    work: bool = False,
    consent: bool = False,
    rate: str = RATE_COMMANDS,
) -> CommandSpec:
    """Describe a command that needs the command key, which asks the person.

    Args:
        ids: The ids that it needs.
        body: The schema of its body.
        result: The schema of a good result.
        may: The ids that it can have.
        work: If it starts or continues work.
        consent: If it sends new content to a model.
        rate: How the relay counts it.

    Returns:
        The entry. The table sets its group.
    """
    return CommandSpec("", COMMAND_KEY, tuple(ids.split()), tuple(may.split()), body, result, work, consent, rate)


_MESSAGE: dict[str, Schema] = {"text": MESSAGE_TEXT}
_MEDIA: dict[str, Schema] = {"media_ids": _list(ID, 10)}
_TRANSFER: dict[str, Schema] = {"transfer_id": ID}
_QUEUED: dict[str, Schema] = {"queued_message_id": ID}
_FOLDER: dict[str, Schema] = {"folder_id": OPAQUE_ID}
# What the person saw in the status. The computer refuses a write when one of these changed.
_BOUND: dict[str, Schema] = {**_FOLDER, "branch": BRANCH, "commit": COMMIT, "remote_key": OPAQUE_ID}
_TERMINAL: dict[str, Schema] = {"terminal_id": ID}
_TASK_STATES = ("done", "failed", "stopped", "lost")
_SIZE: dict[str, Schema] = {"columns": _integer(500, 2), "rows": _integer(300, 2)}
_GIT_DONE = _object({"branch": SHOWN, "commit": COMMIT, "changed": BOOL})
_APPROVE = _object({"request_hash": HASH})

_NEW_MESSAGE = _object({"client_turn_id": ID, **_MESSAGE}, {**_MEDIA, "language": LANGUAGE, "time_zone": TIME_ZONE})
# The ids that a result can have and the log keeps.
RESULT_IDS = (
    "chat_id",
    "turn_id",
    "queued_message_id",
    "transfer_id",
    "media_id",
    "terminal_id",
    "shell_id",
)

# A row with ``hidden`` is a file that the phone may not see. Its path is empty, because the name can be private too.
_CHANGED_FILE = _object(
    {
        "path": SHOWN,
        "change": _one_of("added", "modified", "deleted", "renamed"),
        "added_lines": COUNT,
        "deleted_lines": COUNT,
        "hidden": BOOL,
    },
    # ``note`` tells why there are no lines to show. ``during_turn`` marks a file that no edit tool of the chat reported
    # and that changed while the chat worked, so nobody knows who changed it.
    {"old_path": SHOWN, "note": _one_of("binary", "no_diff"), "during_turn": BOOL},
)
COMMANDS: dict[str, CommandSpec] = {
    STATUS: _device(
        body=_object({"command_id": _pattern(r"[A-Za-z0-9_-]{22}")}),
        result=_object(
            {"state": _one_of("done", "refused", "running", "not_known")},
            {"code": WORD, "reason": WORD, "message": SHOWN, "ids": _object({}, dict.fromkeys(RESULT_IDS, ID))},
        ),
    ),
    "chats.list": _device(body=_object({}, {"cursor": ID}), result=CHAT_LIST),
    "chats.follow_list": _device(body=_object({"after": ID}), result=_object({}, {"snapshot": CHAT_LIST})),
    "chats.open": _device("chat", result=SNAPSHOT),
    "chats.follow": _device("chat", _object({"log_id": ID}, {"after": ID}), _object({}, {"snapshot": SNAPSHOT})),
    "chats.send": _person("chat", _NEW_MESSAGE, _object({"turn_id": ID}), work=True, consent=True),
    "chats.queue": _person(
        "chat",
        _NEW_MESSAGE,
        {
            **_object({}, {**_QUEUED, "turn_id": ID}),
            "oneOf": [{"required": ["queued_message_id"]}, {"required": ["turn_id"]}],
        },
        work=True,
        consent=True,
    ),
    "chats.edit_queued": _person("chat", _object({**_QUEUED, **_MESSAGE}, _MEDIA), work=True, consent=True),
    "chats.send_queued": _person(
        "chat", _object(_QUEUED), _object({"turn_id": ID}), may="turn", work=True, consent=True
    ),
    "chats.resume_queue": _person("chat", result=_object({}, {"turn_id": ID}), work=True, consent=True),
    "chats.steer": _person("chat turn", _object(_MESSAGE, _MEDIA), work=True, consent=True),
    "chats.take_back": _person("chat", _object(_QUEUED), _object(_MESSAGE, _MEDIA)),
    "chats.stop": _device("chat turn", result=_object({"state": _one_of("stopped", "stopping")})),
    "chats.approve": _person("chat turn call", _APPROVE, work=True),
    "chats.deny": _device("chat turn call", _object({}, {"stop_turn": BOOL})),
    "chats.answer": _person(
        "chat turn call",
        _object(
            {
                "answers": _list(
                    _object({"question_id": _text(20_000, 1), "values": _list(_text(20_000), 50)}),
                    50,
                ),
                "skipped": BOOL,
            }
        ),
        work=True,
        consent=True,
    ),
    "chats.compact": _person("chat", work=True, consent=True),
    "limits.read": _device(result=LIMITS),
    "new_chat.capabilities": _device(result=CAPABILITIES),
    "new_chat.start": _person(
        body={
            **_object(
                {
                    "client_turn_id": ID,
                    **_MESSAGE,
                    "model": MODEL,
                    "fast": BOOL,
                    "plan_mode": BOOL,
                    "permission_mode": MODE,
                    "language": LANGUAGE,
                    "time_zone": TIME_ZONE,
                },
                {
                    **_MEDIA,
                    "effort": EFFORT,
                    "account_id": OPAQUE_ID,
                    **_FOLDER,
                    "repository": _object({"repository_id": OPAQUE_ID, "branch": BRANCH}),
                },
            ),
            "oneOf": [{"required": ["folder_id"]}, {"required": ["repository"]}],
        },
        result=_object({"chat_id": ID, "turn_id": ID}),
        work=True,
        consent=True,
    ),
    "controls.read": _device("chat", result=CONTROLS),
    "controls.model": _person("chat", _object({"model": MODEL}, {"effort": EFFORT, "account_id": OPAQUE_ID})),
    # No effort is the default of the model.
    "controls.effort": _person("chat", _object({}, {"effort": EFFORT})),
    "controls.fast": _person("chat", _object({"fast": BOOL})),
    "controls.permission_mode": _person("chat", _object({"permission_mode": MODE})),
    "controls.plan_mode": _person("chat", _object({"plan_mode": BOOL})),
    "controls.answer_plan": _person(
        "chat turn",
        _object(
            {"plan_id": ID, "decision": _one_of("approve", "feedback")},
            {**_MESSAGE, "permission_mode": MODE},
        ),
        _object({}, {"turn_id": ID}),
        work=True,
        consent=True,
    ),
    "controls.approve_session": _person("chat turn call", _APPROVE, work=True),
    # The answers are about the whole chat, so no turn is named.
    # ``compared`` tells that the computer looked for changes of commands in each turn of the chat.
    "changes.list": _person(
        "chat", result=_object({"files": _list(_CHANGED_FILE, 2000), "truncated": BOOL}, {"compared": BOOL})
    ),
    "changes.diff": _person(
        "chat",
        _object({"path": CHANGED_PATH}),
        # ``file`` is the row of the list as it is now, because the chat can change the file after the list.
        _object({"diff": _text(_MAX_LONG_TEXT), "truncated": BOOL}, {"file": _CHANGED_FILE}),
    ),
    "tasks.list": _person(
        "chat",
        result=_object(
            {
                "tasks": _list(
                    _object(
                        {
                            "task_id": TASK_ID,
                            "kind": _one_of("command", "subagent", "other"),
                            "title": SHOWN,
                            "state": _one_of("running", *_TASK_STATES),
                            "stoppable": BOOL,
                        },
                        {"started_at": COUNT, "last_line": SHOWN},
                    ),
                    200,
                )
            },
            {"truncated": BOOL},
        ),
    ),
    "tasks.stop": _device("chat", _object({"task_id": TASK_ID}), _object({"state": _one_of(*_TASK_STATES)})),
    "attachments.begin": _person(
        body=_object({"name": FILE_NAME, "media_type": MEDIA_TYPE, "size": COUNT, "sha256": HASH}),
        result=_object(_TRANSFER),
        may="chat",
    ),
    "attachments.part": _person(
        body=_object({**_TRANSFER, "index": COUNT, "data": FILE_PART}), may="chat", rate=RATE_PARTS
    ),
    "attachments.end": _person(body=_object(_TRANSFER), result=_object({"media_id": ID}), may="chat"),
    "attachments.cancel": _device(body=_object(_TRANSFER), may="chat"),
    "terminal.list": _person(result=_object({"terminals": _list(TERMINAL_STATE, 10)})),
    "terminal.open": _person(
        body={
            **_object(_SIZE, {**_FOLDER, **_TERMINAL, "position": COUNT}),
            "oneOf": [{"required": ["folder_id"]}, {"required": ["terminal_id"]}],
        },
        result=_object(TERMINAL_OUTPUT, _TERMINAL_MODES),
        may="chat",
    ),
    "terminal.follow": _device(
        body=_object({**_TERMINAL, "position": COUNT}), result=_object(TERMINAL_OUTPUT, _TERMINAL_MODES)
    ),
    "terminal.input": _device(
        body=_object({**_TERMINAL, "shell_id": ID, "data": _text(16 * 1024, 1)}), rate=RATE_PARTS
    ),
    "terminal.resize": _device(body=_object({**_TERMINAL, **_SIZE})),
    "terminal.end": _device(body=_object(_TERMINAL)),
    "files.list": _person(
        body=_object(_FOLDER, {"path": PROJECT_PATH, "after": PAGE_MARK}),
        result=_object(
            {
                "entries": _list(
                    _object({"name": SHOWN, "kind": _one_of("file", "folder"), "private": BOOL}, {"size": COUNT}), 1000
                )
            },
            {"next": PAGE_MARK},
        ),
        may="chat",
    ),
    "files.search": _person(
        body=_object({**_FOLDER, "query": _text(256, 1)}),
        result=_object({"paths": _list(SHOWN, 500), "truncated": BOOL}),
        may="chat",
    ),
    "files.read": _person(
        body=_object({**_FOLDER, "path": PROJECT_PATH}, {"offset": COUNT, "version": OPAQUE_ID}),
        result=_object(
            {
                "kind": _one_of("text", "image", "other"),
                "size": COUNT,
                "version": OPAQUE_ID,
                "data": FILE_PART,
                "cut": BOOL,
            },
            {"next": COUNT, "media_type": MEDIA_TYPE},
        ),
        may="chat",
        rate=RATE_PARTS,
    ),
    "git.status": _person(body=_object(_FOLDER), result=GIT_STATUS, may="chat"),
    "git.diff": _person(
        body=_object({**_FOLDER, "path": PROJECT_PATH, "hash": HEX_HASH}),
        result=_object({"diff": _text(_MAX_LONG_TEXT), "cut": BOOL}),
        may="chat",
    ),
    "git.branches": _person(
        body=_object(_FOLDER),
        result=_object(
            {
                "branches": _list(_object({"name": SHOWN, "commit": COMMIT}), 1000),
                "remote_branches": _list(SHOWN, 1000),
                "truncated": BOOL,
            },
            {"current": SHOWN, "default_branch": SHOWN},
        ),
        may="chat",
    ),
    "git.make_branch": _person(body=_object({**_BOUND, "name": BRANCH}), result=_GIT_DONE, may="chat"),
    "git.switch": _person(body=_object({**_BOUND, "name": BRANCH}), result=_GIT_DONE, may="chat"),
    "git.commit": _person(
        body=_object(
            {
                **_BOUND,
                "files": _list(_object({"path": PROJECT_PATH, "hash": HEX_HASH}), 200, 1),
                "message": _text(20_000, 1),
            }
        ),
        result=_GIT_DONE,
        may="chat",
    ),
    "git.pull": _person(body=_object(_BOUND), result=_GIT_DONE, may="chat"),
    "git.push": _person(body=_object(_BOUND), result=_GIT_DONE, may="chat"),
    "git.open_pull_request": _person(
        body=_object({**_BOUND, "title": _text(256, 1), "body": _text(60_000), "draft": BOOL}, {"base": BRANCH}),
        result=_object(PULL_REQUEST),
        may="chat",
    ),
    "git.read_pull_request": _person(
        body=_object(_FOLDER),
        result=_object(
            {},
            {
                "pull_request": _object(
                    {
                        **PULL_REQUEST,
                        "title": SHOWN,
                        "state": NAME,
                        "base": SHOWN,
                        "commit": COMMIT,
                        "review": NAME,
                        "mergeable": NAME,
                        "checks": _list(
                            _object({"name": SHOWN, "state": _one_of("passed", "failed", "running", "skipped")}), 100
                        ),
                    }
                )
            },
        ),
        may="chat",
    ),
    "route.addresses": _device(
        result=_object(
            {
                "addresses": _list(
                    _object({"host": _pattern(r"[0-9.]{7,15}"), "port": _integer(65535, 1)}),
                    32,
                ),
                "certificate_pin": HASH,
            }
        )
    ),
}
COMMANDS = {
    name: replace(spec, group={"limits.read": "chats", STATUS: ""}.get(name, name.split(".")[0]))
    for name, spec in COMMANDS.items()
}

# A refused command can still help the phone: a stale Git command gets the new status.
FAILURE = _object({}, {"status": GIT_STATUS})

EVENTS: dict[str, Schema] = {
    "chat.event": _object({"chat_id": ID, "event_id": ID, "data": OPAQUE_JSON}),
    "chat.approval": _object({"chat_id": ID, "event_id": ID, "approval": APPROVAL}),
    "chat.question": _object({"chat_id": ID, "event_id": ID, "question": QUESTIONS}),
    "chat.answered": _object(
        {"chat_id": ID, "turn_id": ID, "call_id": ID, "device": NAME, "expired": BOOL},
    ),
    "chat.queue": _object({"chat_id": ID, "event_id": ID, "queue": QUEUE}),
    # The phone may not see a chat any more that it follows, and deletes its text.
    "chat.removed": _object({"chat_id": ID}),
    "new_chat.progress": _object({"client_turn_id": ID, "step": _one_of("clone", "start")}, {"percent": _integer(100)}),
    "list.changed": _object({"event_id": ID, "chat": CHAT}),
    "list.removed": _object({"event_id": ID, "chat_id": ID}),
    "list.snapshot": _object({"snapshot": CHAT_LIST}),
    "chat.snapshot": _object({"snapshot": SNAPSHOT}),
    "limits.changed": _object({"limits": LIMITS}),
    "terminal.output": _object(TERMINAL_OUTPUT, _TERMINAL_MODES),
    "terminal.ended": _object({"terminal_id": ID, "reason": WORD}),
}
# The one message that is not encrypted: the server needs it to send a push.
# ``answered`` has the event id of the earlier ``needs_you``, so that its notification goes away.
SIGNAL = _object(
    {"type": _one_of("needs_you", "answered", "done", "failed"), "chat_id": ID, "event_id": ID},
    # Phones that follow the chat now need no push.
    {"skip_phone_ids": _list(ID, 20)},
)


def _check(value: object, schema: Schema) -> None:
    """Refuse a value that a schema does not allow.

    Args:
        value: A decoded JSON value.
        schema: One of the schemas of this module.

    Raises:
        RemoteControlError: ``malformed``.
    """
    kind = schema["type"]
    if kind == "object":
        properties = schema["properties"]
        if (
            not isinstance(value, dict)
            or not properties.keys() >= value.keys() >= set(schema["required"])
            or ("oneOf" in schema and sum(value.keys() >= set(one["required"]) for one in schema["oneOf"]) != 1)
        ):
            _malformed()
        for name, item in value.items():
            _check(item, properties[name])
    elif kind == "array":
        if not isinstance(value, list) or not schema["minItems"] <= len(value) <= schema["maxItems"]:
            _malformed()
        for item in value:
            _check(item, schema["items"])
    elif kind == "string":
        _check_text(value, schema)
    elif kind == "integer":
        if not schema["minimum"] <= read_integer(value) <= schema["maximum"]:
            _malformed()
    elif not isinstance(value, bool):
        _malformed()


def _check_text(value: object, schema: Schema) -> None:
    """Refuse text that a schema does not allow, or that UTF-8 cannot hold.

    Args:
        value: A decoded JSON value.
        schema: A schema with the type ``string``.

    Raises:
        RemoteControlError: ``malformed``.
    """
    if not isinstance(value, str) or not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 2**31):
        _malformed()
    if ("enum" in schema and value not in schema["enum"]) or (
        "pattern" in schema and not re.fullmatch(schema["pattern"], value)
    ):
        _malformed()
    try:
        value.encode()
    except UnicodeEncodeError:
        _malformed()


def _load(data: bytes, schema: Schema) -> dict[str, Any]:
    """Decode a body with the strict JSON rules of the contract.

    Args:
        data: The JSON text in UTF-8.
        schema: What the body must be.

    Returns:
        The body.

    Raises:
        RemoteControlError: ``malformed``.
    """
    try:
        value = json.loads(
            data.decode(),
            object_pairs_hook=_unique_object,
            parse_int=_json_integer,
            parse_float=_malformed,
            parse_constant=_malformed,
        )
    except (ValueError, RecursionError):
        _malformed()
    _check(value, schema)
    return value


def _dump(value: Mapping[str, Any], schema: Schema) -> bytes:
    """Encode a body of this computer, and refuse one that the contract does not allow.

    Args:
        value: The body.
        schema: What the body must be.

    Returns:
        The JSON text in UTF-8.
    """
    _check(value, schema)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def command_bytes(
    version: int,
    computer_id: str,
    phone_id: str,
    session_id: bytes,
    counter: int,
    expires_at: int,
    command_id: bytes,
    command_type: str,
    chat_id: str,
    turn_id: str,
    call_id: str,
    body: bytes,
) -> bytes:
    """Build the bytes that the phone signs for one command.

    Args:
        version: Protocol version of the session.
        computer_id: Id of this computer, made from its key.
        phone_id: Id of the phone, made from its keys.
        session_id: Id of the session.
        counter: Number of the command in the session.
        expires_at: End of the command, in milliseconds on the clock of the computer.
        command_id: 16 random bytes.
        command_type: Name of the command.
        chat_id: The chat, or empty.
        turn_id: The turn, or empty.
        call_id: The approval or question, or empty.
        body: The exact bytes of the body.

    Returns:
        The canonical bytes.
    """
    return canonical(
        "skynet-remote/message/command",
        version,
        computer_id,
        phone_id,
        session_id,
        counter,
        expires_at,
        command_id,
        command_type,
        chat_id,
        turn_id,
        call_id,
        hashlib.sha256(body).digest(),
    )


def events_bytes(version: int, computer_id: str, phone_id: str, session_id: bytes, sequence: int, body: bytes) -> bytes:
    """Build the bytes that the computer signs for one batch of events.

    Args:
        version: Protocol version of the session.
        computer_id: Id of this computer.
        phone_id: Id of the phone.
        session_id: Id of the session.
        sequence: Number of the batch in the session, from 1.
        body: The exact bytes of the body.

    Returns:
        The canonical bytes.
    """
    return canonical(
        "skynet-remote/message/events",
        version,
        computer_id,
        phone_id,
        session_id,
        sequence,
        hashlib.sha256(body).digest(),
    )


def approval_hash(approval: Mapping[str, Any]) -> str:
    """Hash everything that a person reads before they approve.

    Args:
        approval: A value of :data:`APPROVAL`.

    Returns:
        The hash in base64url.
    """
    texts = ("kind", "tool", "title", "detail", "reason", "arguments", "folder_id", "folder_name", "session_warning")
    subagent = approval.get("subagent", {"id": "", "name": ""})
    choices = approval["choices"]
    data = canonical(
        "skynet-remote/message/approval",
        *(approval[name] for name in texts),
        subagent["id"],
        subagent["name"],
        len(choices),
        *choices,
    )
    return to_base64(hashlib.sha256(data).digest())


def approval_to_show(approval: Mapping[str, Any]) -> dict[str, Any]:
    """Cut a request that is too large for the phone, and mark it as not complete.

    Args:
        approval: The full request, with ``complete`` true.

    Returns:
        The request for the snapshot or the event.
    """
    if _can_show(approval):
        return dict(approval)
    room = MAX_APPROVAL_CHARACTERS // 4
    cut = {name: approval[name][:room] for name in _LONG_TEXTS}
    return {**approval, **cut, "complete": False}


_LONG_TEXTS = ("title", "detail", "reason", "arguments")


def _can_show(approval: Mapping[str, Any]) -> bool:
    """Tell if a phone can show a request in full. Swift has the same rule.

    Args:
        approval: The request.

    Returns:
        ``True`` when the phone may approve it.
    """
    return approval["complete"] and sum(len(approval[name]) for name in _LONG_TEXTS) <= MAX_APPROVAL_CHARACTERS


def check_approval(command: Command, waiting: Mapping[str, Any] | None, chat_id: str) -> None:
    """Refuse an approval that does not name exactly the request that waits now.

    The caller holds the lock of its waiting requests around this call and the
    answer, so that the request cannot change in between.

    Args:
        command: ``chats.approve`` or ``controls.approve_session``.
        waiting: The full request that waits under the call id of the command.
        chat_id: The chat of that request.

    Raises:
        RemoteControlError: ``not_waiting``, ``too_large_to_show`` or
            ``request_changed``.
    """
    if waiting is None:
        raise RemoteControlError(Code.NOT_WAITING)
    if (command.chat_id, command.turn_id, command.call_id) != (chat_id, waiting["turn_id"], waiting["call_id"]):
        raise RemoteControlError(Code.REQUEST_CHANGED)
    if not _can_show(waiting):
        raise RemoteControlError(Code.TOO_LARGE_TO_SHOW)
    choice = "accept" if command.type == "chats.approve" else "accept_for_session"
    if command.body["request_hash"] != approval_hash(waiting) or choice not in waiting["choices"]:
        raise RemoteControlError(Code.REQUEST_CHANGED)


@dataclass(frozen=True)
class Command:
    """A command with a correct signature, form and time. The log and the limits are not checked yet."""

    type: str
    command_id: str
    chat_id: str
    turn_id: str
    call_id: str
    expires_at: int
    body: dict[str, Any] = field(repr=False)
    # The same for a repeat in another session, where the counter and expiry differ.
    content_hash: str

    @property
    def spec(self) -> CommandSpec:
        """Return the entry of the command in the table."""
        return COMMANDS[self.type]


@dataclass(frozen=True)
class ExpiredCommand:
    """A signed command that came too late. It has no body and no chat, so nobody can run it.

    :func:`earlier_result` gives the first result when the command ran before,
    and else the refusal ``expired``.
    """

    type: str
    command_id: str
    content_hash: str


class CommandRefusedError(RemoteControlError):
    """A refused command. The phone gets the code as the result of ``command_id``."""

    def __init__(self, code: str, command_id: str, command_type: str) -> None:
        """Store what the result needs.

        Args:
            code: Why the command is refused.
            command_id: The id from the phone.
            command_type: The name from the phone.
        """
        super().__init__(code)
        self.command_id = command_id
        self.command_type = command_type


@dataclass(frozen=True)
class Result:
    """The answer to one command. ``reason`` is a short code of the handler and ``message`` its plain text."""

    code: Code
    body: Mapping[str, Any] = field(default_factory=dict, repr=False)
    reason: str = ""
    message: str = ""
    # A log keeps the code, the reason and the ids. It can drop the rest, so the body of a repeat can miss fields.
    repeated: bool = False


@dataclass(frozen=True)
class LogEntry:
    """What the log knows about a command id.

    ``state`` is ``running``, ``done``, or ``unknown`` when the app stopped
    before the result. ``result`` is set when it is ``done``.
    """

    # The command of the entry had the content hash that the caller gave.
    is_same: bool
    state: str
    result: Result | None = None


class CommandLog(Protocol):
    """A store that keeps each command id of each phone, also after a restart.

    It must not store ``content_hash`` in the open: a short body, such as one typed key, can be guessed from its
    hash. A store on the disk keeps an HMAC of it, with a key from another place.
    """

    def begin(self, phone_id: str, command: Command) -> bool:
        """Store a command before its work starts, in one atomic step.

        Args:
            phone_id: The phone.
            command: The command.

        Returns:
            ``False`` when the phone used this id before.
        """
        ...

    def finish(self, phone_id: str, command_id: str, result: Result) -> None:
        """Store the result after the work: at least the code, the reason and the ids, which :data:`STATUS` needs.

        Args:
            phone_id: The phone.
            command_id: The id of the command.
            result: The first result.
        """
        ...

    def lookup(self, phone_id: str, command_id: str, content_hash: str = "") -> LogEntry | None:
        """Return what the store knows about an id. It changes nothing.

        Args:
            phone_id: The phone that asks. The id of another phone is not known.
            command_id: The id of the command.
            content_hash: The hash of the command that has the id now. It is
                empty when the phone only asks for the state.

        Returns:
            The entry, or ``None`` when this phone never used the id.
        """
        ...


def earlier_result(log: CommandLog, phone_id: str, command: Command | ExpiredCommand) -> Result | None:
    """Let each command id do its work one time, and answer :data:`STATUS`.

    Call it before the limits. The log comes before the 60 seconds, so a phone
    that lost an answer still learns what happened.

    Args:
        log: The store.
        phone_id: The phone that signed the command.
        command: What :meth:`ComputerChannel.read` returned.

    Returns:
        ``None`` when the caller must do the work now and then call
        ``log.finish``. Else the result to send, with no work. It is never
        ``None`` for an :class:`ExpiredCommand`.
    """
    if isinstance(command, Command):
        if command.type == STATUS:
            return _status(log.lookup(phone_id, command.body["command_id"]))
        if log.begin(phone_id, command):
            return None
    entry = log.lookup(phone_id, command.command_id, command.content_hash)
    if entry is None:
        return Result(Code.EXPIRED if isinstance(command, ExpiredCommand) else Code.RESULT_UNKNOWN)
    if not entry.is_same:
        return Result(Code.COMMAND_CHANGED)
    if entry.result is not None:
        return replace(entry.result, repeated=True)
    return Result(Code.IN_PROGRESS if entry.state == "running" else Code.RESULT_UNKNOWN)


# With these reasons a command of a chat did nothing, so the phone can offer to send the text again.
_NOT_STARTED = frozenset({"turn_running", "other_turn", "already_started"})


def _status(entry: LogEntry | None) -> Result:
    """Tell a phone what became of one of its commands, with no text of a chat.

    Args:
        entry: What the log knows about the command.

    Returns:
        The result of :data:`STATUS`.
    """
    if entry is None:
        return Result(Code.OK, {"state": "not_known"})
    if entry.state == "running":
        return Result(Code.OK, {"state": "running"})
    result = entry.result or Result(Code.RESULT_UNKNOWN)
    # A handler can fail after a part of the work, and after a crash nobody knows. So both are not "refused".
    has_run = result.code in (Code.OK, Code.FAILED, Code.RESULT_UNKNOWN) and result.reason not in _NOT_STARTED
    body: dict[str, Any] = {
        "state": "done" if has_run else "refused",
        "code": str(result.code),
        "ids": {name: result.body[name] for name in RESULT_IDS if name in result.body},
    }
    body |= {
        name: text
        for name, text in (("reason", result.reason), ("message", result.message[: SHOWN["maxLength"]]))
        if text
    }
    return Result(Code.OK, body)


def can_replay(events: Sequence[Mapping[str, Any]]) -> bool:
    """Tell if a phone gets the events that it missed, or a snapshot.

    Args:
        events: All events after the last one that the phone has.

    Returns:
        ``False`` above ``MAX_REPLAY_EVENTS`` events or ``MAX_REPLAY_BYTES``.
    """
    if len(events) > MAX_REPLAY_EVENTS:
        return False
    size = 0
    for event in events:
        size += len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode())
        if size > MAX_REPLAY_BYTES:
            return False
    return True


def _read_id(value: object) -> str:
    """Read a chat, turn or call id of a command head.

    Args:
        value: A decoded JSON value.

    Returns:
        The id, or an empty text.
    """
    if value != "":
        _check(value, ID)
    return str(value)


def _read_text(value: object) -> str:
    """Read any text of a command head.

    Args:
        value: A decoded JSON value.

    Returns:
        The text.
    """
    return value if isinstance(value, str) else _malformed()


_COMMAND_READERS = {
    "type": _read_text,
    "command_id": read_exact(COMMAND_ID_BYTES),
    "counter": read_integer,
    "expires_at": read_integer,
    "chat_id": _read_id,
    "turn_id": _read_id,
    "call_id": _read_id,
    "signature": read_exact(SIGNATURE_BYTES),
}


class ComputerChannel:
    """Read the commands of one phone in one session, and make the messages for it.

    Methods can run in different threads. The caller sends the texts of one
    call together and in the order of the calls.
    """

    def __init__(
        self,
        session: Session,
        computer_key: ec.EllipticCurvePrivateKey,
        phone: PairedPhone,
        clock: Callable[[], int],
    ) -> None:
        """Start the counters of a new session.

        Args:
            session: The open session.
            computer_key: Private signing key of this computer.
            phone: The phone of the session.
            clock: The time of this computer in milliseconds.
        """
        self._session = session
        self._computer_key = computer_key
        self._computer_id = computer_id_for(public_key_bytes(computer_key))
        self._phone = phone
        self._clock = clock
        self._counter = 0
        self._sequence = 0
        self._lock = threading.Lock()

    def ready(self, limits: Mapping[str, Any], app_version: str) -> list[str]:
        """Make the first message, which gives the phone the time and the limits.

        Args:
            limits: A value of :data:`LIMITS`.
            app_version: Version of the Skynet app.

        Returns:
            The texts to send.
        """
        values = {"time": self._clock(), "app_version": app_version, "limits": limits, "features": list(FEATURES)}
        body = _dump(values, READY)
        with self._lock:
            return self._seal("remote.ready", {}, body)

    def read(self, text: str) -> Command | ExpiredCommand | None:
        """Decrypt and check one command.

        Args:
            text: The JSON text from the phone.

        Returns:
            What to give to :func:`earlier_result`, or ``None`` for a text with
            a counter that is not higher than the last one. A route can bring a
            text two times or late, so drop it with no answer.

        Raises:
            RemoteControlError: The text is no command, and gets no answer.
            CommandRefusedError: The command is refused, and the phone gets the code.
        """
        with self._lock:
            try:
                message = self._session.open(text)
            except RemoteControlError as error:
                if error.code == Code.REPLAYED:
                    return None
                raise
            return self.read_plain(message.type, message.body)

    def read_plain(self, message_type: str, data: bytes) -> Command | ExpiredCommand:
        """Check one decrypted command. :meth:`read` calls this under its lock.

        Args:
            message_type: The type from the encrypted header.
            data: The head line and the body.

        Returns:
            The command, or the form of a late one that nobody can run.

        Raises:
            RemoteControlError: The data is no command.
            CommandRefusedError: The command is refused.
        """
        head_line, _, body = data.partition(b"\n")
        try:
            head = decode_wire(head_line.decode(), "remote.command", _COMMAND_READERS)
        except UnicodeDecodeError:
            _malformed()
        command_id = to_base64(head["command_id"])
        try:
            return self._checked(message_type, head, command_id, body)
        except RemoteControlError as error:
            raise CommandRefusedError(error.code, command_id, message_type) from None

    def _checked(
        self, message_type: str, head: dict[str, Any], command_id: str, body: bytes
    ) -> Command | ExpiredCommand:
        """Check one command: list, signature, counter, a time that is too far away, form, and then if it is late.

        Args:
            message_type: The type from the encrypted header.
            head: The decoded head.
            command_id: The id as text.
            body: The exact bytes of the body.

        Returns:
            The command, or the form of a late one that nobody can run.

        Raises:
            RemoteControlError: The first rule that does not hold.
        """
        if head["type"] != message_type:
            _malformed()
        spec = COMMANDS.get(message_type)
        if spec is None:
            raise RemoteControlError(Code.UNKNOWN_COMMAND)
        ids = {name: head[f"{name}_id"] for name in ("chat", "turn", "call")}
        signed = command_bytes(
            self._session.version,
            self._computer_id,
            self._phone.phone_id,
            self._session.session_id,
            head["counter"],
            head["expires_at"],
            head["command_id"],
            message_type,
            *ids.values(),
            body,
        )
        self._check_signature(spec, head["signature"], signed)
        if head["counter"] <= self._counter:
            raise RemoteControlError(Code.REPLAYED)
        self._counter = head["counter"]
        left = head["expires_at"] - self._clock()
        if left > COMMAND_MILLISECONDS + _CLOCK_SLACK_MILLISECONDS:
            raise RemoteControlError(Code.BAD_EXPIRY)
        if len(body) > MAX_COMMAND_BODY_BYTES:
            raise RemoteControlError(Code.TOO_LARGE)
        given = {name for name, value in ids.items() if value}
        if not {*spec.ids, *spec.optional_ids} >= given >= set(spec.ids):
            _malformed()
        content = canonical("skynet-remote/message/content", message_type, *ids.values(), hashlib.sha256(body).digest())
        content_hash = to_base64(hashlib.sha256(content).digest())
        fields = _load(body, spec.body)
        # The log can know this command, so the time alone does not refuse it here.
        if left <= 0:
            return ExpiredCommand(message_type, command_id, content_hash)
        return Command(
            type=message_type,
            command_id=command_id,
            chat_id=ids["chat"],
            turn_id=ids["turn"],
            call_id=ids["call"],
            expires_at=head["expires_at"],
            body=fields,
            content_hash=content_hash,
        )

    def _check_signature(self, spec: CommandSpec, signature: bytes, signed: bytes) -> None:
        """Accept only the key that the table names.

        Args:
            spec: The entry of the command.
            signature: The signature from the phone.
            signed: The canonical bytes.

        Raises:
            RemoteControlError: ``wrong_key`` for the other key of the phone,
                else ``bad_signature``.
        """
        keys = [self._phone.device_key, self._phone.command_key]
        needed, other = keys if spec.key == DEVICE_KEY else reversed(keys)
        try:
            verify_signature(needed, signature, signed)
        except RemoteControlError:
            verify_signature(other, signature, signed)
            raise RemoteControlError(Code.WRONG_KEY) from None

    def result(self, command_id: str, command_type: str, result: Result) -> list[str]:
        """Make the answer to one command.

        Args:
            command_id: The id of the command.
            command_type: The name of the command. It can be unknown.
            result: The answer.

        Returns:
            The texts to send. An answer above ``MAX_PARTS`` parts becomes the
            failure ``too_large``, so that the phone never waits for nothing.

        Raises:
            RemoteControlError: ``malformed`` for a body or a reason that the contract does not allow.
        """
        if result.reason:
            _check(result.reason, WORD)
        schema = COMMANDS[command_type].result if result.code == Code.OK else FAILURE
        if result.repeated:
            schema = {**schema, "required": [], "oneOf": [{"required": []}]}
        body = _dump(result.body, schema)
        head = {
            "command_id": command_id,
            "type": command_type,
            "code": result.code,
            "reason": result.reason,
            "message": result.message,
            "repeated": result.repeated,
        }
        with self._lock:
            try:
                return self._seal("remote.result", head, body)
            except RemoteControlError as error:
                if error.code != Code.TOO_LARGE:
                    raise
                return self._seal("remote.result", {**head, "code": Code.TOO_LARGE, "reason": "", "message": ""}, b"{}")

    def events(self, events: Sequence[Mapping[str, Any]]) -> list[str]:
        """Sign one batch of events.

        Args:
            events: Each one has a ``type`` of :data:`EVENTS` and its fields.

        Returns:
            The texts to send.

        Raises:
            RemoteControlError: ``malformed`` for an unknown event.
        """
        for event in events:
            schema = EVENTS.get(event["type"])
            if schema is None:
                _malformed()
            _check({name: value for name, value in event.items() if name != "type"}, schema)
        body = json.dumps({"events": list(events)}, ensure_ascii=False, separators=(",", ":")).encode()
        with self._lock:
            sequence = self._sequence + 1
            signed = events_bytes(
                self._session.version,
                self._computer_id,
                self._phone.phone_id,
                self._session.session_id,
                sequence,
                body,
            )
            head = {"sequence": sequence, "signature": to_base64(sign(self._computer_key, signed))}
            texts = self._seal("remote.events", head, body)
            self._sequence = sequence
            return texts

    def _seal(self, kind: str, head: Mapping[str, Any], body: bytes) -> list[str]:
        """Encrypt one message, in parts when it is larger than one session message.

        Args:
            kind: The message kind.
            head: The fields of the head line.
            body: The body.

        Returns:
            The texts to send.

        Raises:
            RemoteControlError: ``too_large`` above ``MAX_PARTS`` parts.
        """
        return [self._session.seal(kind, part) for part in to_parts(encode_wire(kind, head).encode() + b"\n" + body)]


def to_parts(data: bytes) -> list[bytes]:
    """Split a message for the phone so that each part fits into one session message.

    Args:
        data: The head line and the body.

    Returns:
        Each part: its number from 1, the number of parts, and the bytes.

    Raises:
        RemoteControlError: ``too_large`` above ``MAX_PARTS`` parts.
    """
    room = MAX_PLAINTEXT_BYTES - _PART_HEADER_BYTES
    pieces = [data[start : start + room] for start in range(0, len(data), room)]
    if len(pieces) > MAX_PARTS:
        raise RemoteControlError(Code.TOO_LARGE)
    return [
        number.to_bytes(4, "big") + len(pieces).to_bytes(4, "big") + piece for number, piece in enumerate(pieces, 1)
    ]


def push_signal(signal_type: str, chat_id: str, event_id: str, skip_phone_ids: Sequence[str] = ()) -> dict[str, Any]:
    """Make what the server gets to send a push. It has no content of the chat.

    Args:
        signal_type: ``needs_you``, ``answered``, ``done`` or ``failed``.
        chat_id: The opaque chat id.
        event_id: The id of the event; for ``answered``, of the earlier ``needs_you``.
        skip_phone_ids: The phones that follow the chat now.

    Returns:
        A value of :data:`SIGNAL`.
    """
    signal: dict[str, Any] = {"type": signal_type, "chat_id": chat_id, "event_id": event_id}
    if skip_phone_ids:
        signal["skip_phone_ids"] = list(skip_phone_ids)
    _check(signal, SIGNAL)
    return signal


def signal_message(signal: Mapping[str, Any], computer: str, link_id: str) -> bytes:
    """Build the canonical bytes that a computer signs to ask this server for a push.

    A repeat of a signal needs no challenge: the server sends one push for each event id.

    Args:
        signal: A value of ``SIGNAL``.
        computer: The computer id.
        link_id: The desktop link of the caller.

    Returns:
        The message.
    """
    return canonical(
        "skynet-remote/server/signal",
        computer,
        link_id,
        signal["type"],
        signal["chat_id"],
        signal["event_id"],
        *signal.get("skip_phone_ids", ()),
    )
