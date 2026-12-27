"""Store the limits of phone control and say yes or no to each phone command (SKY-1739).

:func:`check` is the one place that decides. It reads the limits from the local
database for each command, so a limit that the person lowers holds at once. It
raises for a refusal, so a caller cannot miss the answer.

Each function that lowers a limit works at once. Each one that turns something
on returns a :class:`~.dialog_proof.WaitingChange`, and only :func:`confirm` with
the proof of the person's answer stores it.
"""

from __future__ import annotations

import base64
import os
import re
import stat
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...config import settings
from ...safe_paths import check_links
from ...storage.models import (
    AgentConversationModel,
    RemoteControlChatModel,
    RemoteControlFolderModel,
    RemoteControlLimitsModel,
    RemoteControlPhoneModel,
)
from ..chat_providers.base import LEGACY_TRUST_MODES, ChatMode
from ..clones import CLONES_FOLDER, WorkspaceError, clone_folder
from ..picked_folders import folder_refusal
from . import dialog_proof
from .dialog_proof import Change, WaitingChange

# The one copy of the command table until the protocol module of SKY-1733 exists. Then import its table here.
_GROUPS: dict[str, str] = {
    "chats": "list open follow send steer take_back stop approve deny answer compact",
    "new_chat": "capabilities start",
    "controls": "model effort fast permission_mode plan_mode answer_plan approve_session",
    "changes": "list diff",
    "tasks": "list stop",
    "attachments": "begin part end",
    "terminal": "list open input resize end",
    "files": "list search read",
    "git": "status branches make_branch switch commit pull push open_pull_request read_pull_request",
    "route": "addresses",
}
COMMAND_GROUPS: dict[str, str] = {
    **{f"{group}.{name}": group for group, names in _GROUPS.items() for name in names.split()},
    "limits.read": "chats",
}

SwitchedGroup = Literal["terminal", "files", "git", "route"]
SWITCHED_GROUPS: tuple[SwitchedGroup, ...] = ("terminal", "files", "git", "route")
Switch = Literal["enabled", "all_chats", "full_access", "terminal", "files", "git", "route", "session_approval"]

# From narrow to wide.
_MODES = (ChatMode.SUPERVISED, ChatMode.AUTO_ACCEPT_EDITS, ChatMode.AUTO, ChatMode.FULL_ACCESS)
# Each of these starts or continues work, so it is refused while the chat runs in a wider mode than the limit.
_WORK = frozenset(
    {
        "chats.send",
        "chats.steer",
        "chats.approve",
        "chats.answer",
        "chats.compact",
        "controls.answer_plan",
        "controls.approve_session",
    }
)
_SETS_MODE = frozenset({"new_chat.start", "controls.permission_mode"})
_NEEDS_FOLDER = frozenset({"new_chat.start"})
_NEEDS_CHAT_OR_FOLDER = frozenset(
    {"terminal.open", *(name for name, group in COMMAND_GROUPS.items() if group in {"files", "git"})}
)
_NEEDS_NO_PLACE = frozenset(
    {
        "chats.list",
        "limits.read",
        "new_chat.capabilities",
        "route.addresses",
        # These name a terminal that the phone opened, and the terminal handler checks whose it is.
        "terminal.list",
        "terminal.input",
        "terminal.resize",
        "terminal.end",
    }
)

NOT_ALLOWED = "not_allowed"
Reason = Literal["off", "phone", "command", "group", "session_approval", "chat", "folder", "mode"]
_PHONE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DIGITS = re.compile(r"[0-9]{6}")
_NAME_MAX = 100
_KEY_BYTES = 65
_BIDI_CONTROLS = frozenset({"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"})


class CommandRefusedError(Exception):
    """Refuse a phone command.

    The phone gets only :data:`NOT_ALLOWED`. ``reason`` is for the computer, because it can tell
    that a hidden chat or folder exists.
    """

    def __init__(self, reason: Reason) -> None:
        """Keep the reason.

        Args:
            reason: The limit that refused the command.
        """
        super().__init__(reason)
        self.reason: Reason = reason


class FolderRefusedError(ValueError):
    """The person cannot give this folder to a phone."""


class ChatMissingError(LookupError):
    """The user has no such chat."""


class PhoneKnownError(ValueError):
    """The phone id is paired with other keys already. The person must remove it first."""


@dataclass(frozen=True)
class Folder:
    """An approved folder. ``kind`` is ``folder``, or ``clones`` for the repositories that Skynet clones."""

    id: str
    path: str
    kind: str


@dataclass(frozen=True)
class Phone:
    """A paired phone with its two public keys."""

    phone_id: str
    name: str
    device_public_key: bytes
    command_public_key: bytes
    paired_at: datetime


def normalize_mode(value: str | None) -> ChatMode | None:
    """Read a permission mode, also by its old name.

    Args:
        value: The mode, for example ``auto`` or the old ``auto_safe``.

    Returns:
        The mode, or ``None`` for a mode that is not known.
    """
    if not isinstance(value, str):
        return None
    try:
        return ChatMode(LEGACY_TRUST_MODES.get(value, value))
    except ValueError:
        return None


def _holds(root: str, folder: str) -> bool:
    """Tell whether an approved folder is or holds another folder now, after links.

    The folders compare by their identity on the disk, not by their text. So letter case counts only on a disk
    where it makes another folder.

    Args:
        root: The real path that the person approved.
        folder: The absolute path to look for. Its last parts may be missing.

    Returns:
        False also when a link replaced the approved folder or a folder above it, and when the disk gives an error.
    """
    if not Path(folder).is_absolute():
        return False
    try:
        # Before anything follows a link: Windows would send the user's login to the server that it leads to.
        check_links(root)
        check_links(folder)
        if os.path.realpath(root) != root:
            return False
        approved = os.lstat(root)
        # Without an identity, two folders of the disk would look the same.
        if not stat.S_ISDIR(approved.st_mode) or not approved.st_ino:
            return False
        real = Path(folder).resolve()
        for step in (real, *real.parents):
            try:
                if os.path.samestat(os.lstat(step), approved):
                    return True
            except FileNotFoundError:
                continue
    except (OSError, ValueError, RuntimeError):
        return False
    return False


def chat_folders(row: AgentConversationModel) -> list[str]:
    """Name the folders on this computer that a chat works in.

    Args:
        row: The chat.

    Returns:
        The chat's folder, or the clone of each of its GitHub repositories. Empty for a chat with no folder,
        which works in a hidden folder of Skynet, and for a repository that has no clone here.
    """
    if row.repo_provider == "local":
        return [row.repo_path] if row.repo_path else []
    if row.repo_provider != "github":
        return []
    names = [row.repository or "", *(str(extra.get("repository") or "") for extra in row.extra_repositories or [])]
    try:
        return [str(clone_folder(settings.local_state_dir, name)) for name in names]
    except WorkspaceError:
        return []


@dataclass(frozen=True)
class Limits:
    """The limits of one user at one moment."""

    username: str
    enabled: bool
    all_chats: bool
    max_mode: ChatMode
    full_access: bool
    groups: frozenset[str]
    session_approval: bool
    folders: tuple[Folder, ...]
    chats: Mapping[str, bool]
    phones: tuple[Phone, ...]

    def highest_mode(self) -> ChatMode:
        """Return the widest mode that a phone may use.

        Returns:
            ``full_access`` only when its own switch is on.
        """
        return ChatMode.FULL_ACCESS if self.full_access else self.max_mode

    def allows_mode(self, mode: str | None) -> bool:
        """Compare a mode with the limit.

        Args:
            mode: The mode, also by its old name.

        Returns:
            False also for a mode that is missing or not known.
        """
        known = normalize_mode(mode)
        return known is not None and _MODES.index(known) <= _MODES.index(self.highest_mode())

    def allows_folder(self, folder: str) -> bool:
        """Tell whether a folder is in an approved folder now.

        Args:
            folder: The absolute path.

        Returns:
            True when its real path is an approved folder or below one.
        """
        return any(_holds(approved.path, folder) for approved in self.folders)

    def allows_chat(self, row: AgentConversationModel) -> bool:
        """Tell whether a phone may know a chat. Use it for each row of a list.

        Args:
            row: The chat.

        Returns:
            True when the person did not take the chat out, and each of its folders is approved.
        """
        folders = chat_folders(row)
        return (
            self.enabled
            and row.username == self.username
            and self.chats.get(row.id, self.all_chats)
            and bool(folders)
            and all(self.allows_folder(folder) for folder in folders)
        )


def _load(session: Session, username: str) -> Limits:
    """Read the limits of a user.

    Args:
        session: An open session.
        username: The local user.

    Returns:
        The limits. A user with no row has each limit off or at its lowest value.
    """
    row = session.get(RemoteControlLimitsModel, username)
    folders = session.scalars(select(RemoteControlFolderModel).where(RemoteControlFolderModel.username == username))
    chats = session.scalars(select(RemoteControlChatModel).where(RemoteControlChatModel.username == username))
    phones = session.scalars(
        select(RemoteControlPhoneModel)
        .where(RemoteControlPhoneModel.username == username)
        .order_by(RemoteControlPhoneModel.paired_at)
    )
    return Limits(
        username=username,
        enabled=row is not None and row.enabled,
        all_chats=row is None or row.all_chats,
        max_mode=normalize_mode(row.max_mode if row else None) or ChatMode.SUPERVISED,
        full_access=row is not None and row.full_access,
        groups=frozenset(group for group in SWITCHED_GROUPS if row is not None and getattr(row, group)),
        session_approval=row is not None and row.session_approval,
        folders=tuple(Folder(id=folder.id, path=folder.path, kind=folder.kind) for folder in folders),
        chats={chat.conversation_id: chat.allowed for chat in chats},
        phones=tuple(
            Phone(
                phone_id=phone.phone_id,
                name=phone.name,
                device_public_key=phone.device_public_key,
                command_public_key=phone.command_public_key,
                paired_at=phone.paired_at if phone.paired_at.tzinfo else phone.paired_at.replace(tzinfo=UTC),
            )
            for phone in phones
        ),
    )


def read_limits(engine: Engine, username: str) -> Limits:
    """Read the limits of a user.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The limits now. Read them again for each command and each list.
    """
    with Session(engine) as session:
        return _load(session, username)


def check(
    engine: Engine,
    username: str,
    *,
    phone_id: str,
    command: str,
    conversation_id: str | None = None,
    folder: str | None = None,
    mode: str | None = None,
    new_mode: str | None = None,
) -> Limits:
    """Refuse a phone command that a limit does not allow.

    The caller checked the signature, the session and the expiry before. A chat, a folder or a new mode that is
    given is always checked, also when the command does not need one.

    Args:
        engine: The local database.
        username: The local user.
        phone_id: The phone that signed the command.
        command: The name of the command.
        conversation_id: The chat of the command.
        folder: The path of the folder that the computer found for the phone's folder id, or the clone of a repository.
        mode: The mode of the turn that runs now, also of a turn from the desk, or the mode of a chat that waits.
        new_mode: The mode that the command asks for: a new chat, a mode change, or the work after a plan.

    Returns:
        The limits that allowed the command.

    Raises:
        CommandRefusedError: The command is refused. Do no work.
    """
    with Session(engine) as session:
        limits = _load(session, username)
        chat = session.get(AgentConversationModel, conversation_id) if conversation_id else None
    if not limits.enabled:
        raise CommandRefusedError("off")
    if all(phone.phone_id != phone_id for phone in limits.phones):
        raise CommandRefusedError("phone")
    group = COMMAND_GROUPS.get(command)
    if group is None:
        raise CommandRefusedError("command")
    if group in SWITCHED_GROUPS and group not in limits.groups:
        raise CommandRefusedError("group")
    if command == "controls.approve_session" and not limits.session_approval:
        raise CommandRefusedError("session_approval")
    if conversation_id is None:
        if command not in _NEEDS_NO_PLACE | _NEEDS_FOLDER | _NEEDS_CHAT_OR_FOLDER:
            raise CommandRefusedError("chat")
        if folder is None and command not in _NEEDS_NO_PLACE:
            raise CommandRefusedError("folder")
    elif chat is None or not limits.allows_chat(chat):
        raise CommandRefusedError("chat")
    if (folder is None and command in _NEEDS_FOLDER) or (folder is not None and not limits.allows_folder(folder)):
        raise CommandRefusedError("folder")
    if command in _WORK and not limits.allows_mode(mode):
        raise CommandRefusedError("mode")
    if (command in _SETS_MODE or new_mode is not None) and not limits.allows_mode(new_mode):
        raise CommandRefusedError("mode")
    return limits


def _limits_row(session: Session, username: str) -> RemoteControlLimitsModel:
    """Lock the user's row of limits, and make it when it is missing.

    Args:
        session: An open transaction.
        username: The local user.

    Returns:
        The row.
    """
    row = session.get(RemoteControlLimitsModel, username, with_for_update=True)
    if row is not None:
        return row
    try:
        with session.begin_nested():
            session.add(RemoteControlLimitsModel(username=username))
    except IntegrityError:
        # Another request made the row at the same time.
        pass
    return session.get_one(RemoteControlLimitsModel, username, with_for_update=True)


def set_switch(engine: Engine, username: str, name: Switch, on: bool) -> WaitingChange | None:
    """Turn a limit off at once, or ask the person to turn it on.

    Args:
        engine: The local database.
        username: The local user.
        name: The switch.
        on: The new value.

    Returns:
        The change that waits for the person, or ``None`` when the switch now has the value.

    Raises:
        NoDialogError: The change needs a dialog, and the desktop app gave no secret.
    """
    with Session(engine) as session, session.begin():
        row = _limits_row(session, username)
        if on and not getattr(row, name):
            return dialog_proof.ask(username, Change("turn_on", (("switch", name),)))
        setattr(row, name, on)
        if name == "enabled" and not on:
            dialog_proof.drop_all(username)
    return None


def set_max_mode(engine: Engine, username: str, mode: ChatMode) -> WaitingChange | None:
    """Lower the highest mode at once, or ask the person to raise it.

    A lower mode also turns the switch for ``full_access`` off, or the lower limit would have no effect.

    Args:
        engine: The local database.
        username: The local user.
        mode: The new highest mode.

    Returns:
        The change that waits for the person, or ``None`` when the limit now has the value.

    Raises:
        ValueError: The mode is ``full_access``, which has its own switch.
        NoDialogError: The change needs a dialog, and the desktop app gave no secret.
    """
    if mode is ChatMode.FULL_ACCESS:
        raise ValueError("full_access has its own switch.")
    with Session(engine) as session, session.begin():
        row = _limits_row(session, username)
        now = _MODES.index(normalize_mode(row.max_mode) or ChatMode.SUPERVISED)
        if _MODES.index(mode) > now:
            return dialog_proof.ask(username, Change("raise_mode", (("mode", mode.value),)))
        if _MODES.index(mode) < now:
            row.max_mode = mode.value
            row.full_access = False
    return None


def _own_chat(session: Session, username: str, conversation_id: str) -> AgentConversationModel:
    """Find a chat of the user.

    Args:
        session: An open session.
        username: The local user.
        conversation_id: The chat.

    Returns:
        The row.

    Raises:
        ChatMissingError: There is no such chat, or it belongs to another user.
    """
    row = session.get(AgentConversationModel, conversation_id)
    if row is None or row.username != username:
        raise ChatMissingError
    return row


def set_chat(engine: Engine, username: str, conversation_id: str, allowed: bool) -> WaitingChange | None:
    """Take a chat out at once, or ask the person to put it on the phone.

    Args:
        engine: The local database.
        username: The local user.
        conversation_id: The chat.
        allowed: Whether a phone may use the chat.

    Returns:
        The change that waits for the person, or ``None`` when nothing waits.

    Raises:
        ChatMissingError: The user has no such chat.
        NoDialogError: The change needs a dialog, and the desktop app gave no secret.
    """
    with Session(engine) as session, session.begin():
        title = _own_chat(session, username, conversation_id).title
        limits = _load(session, username)
        if not allowed:
            session.merge(RemoteControlChatModel(conversation_id=conversation_id, username=username, allowed=False))
        elif not limits.chats.get(conversation_id, limits.all_chats):
            shown = "".join(char for char in title if _is_plain(char))
            return dialog_proof.ask(username, Change("allow_chat", (("chat_id", conversation_id), ("title", shown))))
    return None


def _is_plain(char: str) -> bool:
    """Tell whether a character cannot change how a dialog shows the text around it.

    Args:
        char: One character.

    Returns:
        False for a control character, a line break and a character that turns the text direction.
    """
    return (
        unicodedata.category(char) not in {"Cc", "Cs", "Zl", "Zp"}
        and unicodedata.bidirectional(char) not in _BIDI_CONTROLS
    )


def _checked_folder(path: str, kind: str) -> str:
    """Find the real path of a folder that the person wants to approve.

    Args:
        path: The absolute path.
        kind: ``folder`` or ``clones``.

    Returns:
        The real path.

    Raises:
        FolderRefusedError: The path is not a folder, is too broad, holds app data or keys, or cannot be shown.
    """
    if not Path(path).is_absolute():
        raise FolderRefusedError("The path must be absolute.")
    try:
        check_links(path)
        real = os.path.realpath(path)
    except (OSError, ValueError) as exc:
        raise FolderRefusedError("The path is not a folder.") from exc
    # Skynet's own folder is app data, which folder_refusal refuses. The path of the clones comes from the settings.
    if kind != "clones" and (reason := folder_refusal(real)):
        raise FolderRefusedError(reason)
    if not all(_is_plain(char) for char in real):
        raise FolderRefusedError("The path has characters that a dialog cannot show.")
    return real


def ask_folder(username: str, path: str | None) -> WaitingChange:
    """Ask the person to approve a folder for the phone.

    Args:
        username: The local user.
        path: The absolute path, or ``None`` for the repositories that Skynet clones.

    Returns:
        The change that waits for the person. It holds the real path.

    Raises:
        FolderRefusedError: The person cannot give this folder to a phone.
        NoDialogError: The desktop app gave no secret.
    """
    kind = "folder" if path is not None else "clones"
    if path is None:
        if not settings.local_state_dir:
            raise FolderRefusedError("The desktop app gave no local state folder.")
        path = str(Path(settings.local_state_dir) / CLONES_FOLDER)
    real = _checked_folder(path, kind)
    return dialog_proof.ask(username, Change("add_folder", (("kind", kind), ("path", real))))


def _public_key(value: bytes) -> bytes:
    """Check a public key of a phone.

    Args:
        value: The key.

    Returns:
        The same bytes.

    Raises:
        ValueError: It is not a P-256 point in the 65-byte uncompressed form.
    """
    if len(value) != _KEY_BYTES:
        raise ValueError("The key has a wrong length.")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), value)
    return value


def ask_phone(
    username: str, *, phone_id: str, name: str, device_public_key: bytes, command_public_key: bytes, digits: str
) -> WaitingChange:
    """Ask the person to allow a phone. The pairing code calls this; no route does.

    Args:
        username: The local user.
        phone_id: The id that the pairing made from the two keys.
        name: The name of the phone.
        device_public_key: The key for commands without Face ID, as 65 raw bytes.
        command_public_key: The key for commands with Face ID, as 65 raw bytes.
        digits: The 6 digits that both screens show.

    Returns:
        The change that waits for the person.

    Raises:
        ValueError: A value has another form, or the two keys are the same.
        NoDialogError: The desktop app gave no secret.
    """
    if not _PHONE_ID.fullmatch(phone_id) or not _DIGITS.fullmatch(digits):
        raise ValueError("The phone id or the digits are not valid.")
    if not name.strip() or len(name) > _NAME_MAX or not all(_is_plain(char) for char in name):
        raise ValueError("The name of the phone is not valid.")
    if _public_key(device_public_key) == _public_key(command_public_key):
        raise ValueError("A phone needs two different keys.")
    fields = (
        ("phone_id", phone_id),
        ("name", name),
        ("device_public_key", base64.b64encode(device_public_key).decode()),
        ("command_public_key", base64.b64encode(command_public_key).decode()),
        ("digits", digits),
    )
    return dialog_proof.ask(username, Change("allow_phone", fields))


def confirm(engine: Engine, username: str, change_id: str, proof: str) -> Change:
    """Store a change after the desktop main process proved the person's answer.

    Args:
        engine: The local database.
        username: The local user.
        change_id: The id of the change.
        proof: The proof, see :mod:`.dialog_proof`.

    Returns:
        The change that is now stored.

    Raises:
        ConsentError: The proof does not allow this change.
        FolderRefusedError: The folder is another one than the person saw, for example because a link replaced it.
        ChatMissingError: The chat was deleted.
        PhoneKnownError: The phone is paired with other keys.
    """
    with Session(engine) as session, session.begin():
        # First the lock, then the proof: a sign-out at the same time removes what this stores, or ends the change.
        row = _limits_row(session, username)
        change = dialog_proof.take(username, change_id, proof)
        values = dict(change.fields)
        if change.action == "turn_on":
            setattr(row, values["switch"], True)
        elif change.action == "raise_mode":
            row.max_mode = values["mode"]
        elif change.action == "allow_chat":
            _own_chat(session, username, values["chat_id"])
            session.merge(RemoteControlChatModel(conversation_id=values["chat_id"], username=username, allowed=True))
        elif change.action == "add_folder":
            _add_folder(session, username, values["path"], values["kind"])
        elif change.action == "allow_phone":
            _add_phone(session, username, values)
        else:
            raise ValueError(change.action)
    return change


def _add_folder(session: Session, username: str, path: str, kind: str) -> None:
    """Store an approved folder one time.

    Args:
        session: An open transaction.
        username: The local user.
        path: The real path that the person saw.
        kind: ``folder`` or ``clones``.

    Raises:
        FolderRefusedError: The path now leads to another folder.
    """
    if _checked_folder(path, kind) != path:
        raise FolderRefusedError("The folder changed. Choose it again.")
    known = select(RemoteControlFolderModel.id).where(
        RemoteControlFolderModel.username == username,
        RemoteControlFolderModel.path == path,
        RemoteControlFolderModel.kind == kind,
    )
    if session.scalar(known) is None:
        session.add(RemoteControlFolderModel(username=username, path=path, kind=kind))


def _add_phone(session: Session, username: str, values: Mapping[str, str]) -> None:
    """Store a phone that the person allowed.

    Args:
        session: An open transaction.
        username: The local user.
        values: The fields of the change.

    Raises:
        PhoneKnownError: The phone id has other keys already.
    """
    device = base64.b64decode(values["device_public_key"])
    command = base64.b64decode(values["command_public_key"])
    known = session.get(RemoteControlPhoneModel, (username, values["phone_id"]))
    if known is not None and (known.device_public_key, known.command_public_key) != (device, command):
        raise PhoneKnownError
    session.merge(
        RemoteControlPhoneModel(
            username=username,
            phone_id=values["phone_id"],
            name=values["name"],
            device_public_key=device,
            command_public_key=command,
            paired_at=datetime.now(UTC),
        )
    )


def remove_folder(engine: Engine, username: str, folder_id: str) -> None:
    """Take a folder away from the phone at once.

    Args:
        engine: The local database.
        username: The local user.
        folder_id: The id of the folder.
    """
    with Session(engine) as session, session.begin():
        session.execute(
            delete(RemoteControlFolderModel).where(
                RemoteControlFolderModel.username == username, RemoteControlFolderModel.id == folder_id
            )
        )


def remove_phone(engine: Engine, username: str, phone_id: str) -> None:
    """Remove a paired phone at once. Its log stays.

    Args:
        engine: The local database.
        username: The local user.
        phone_id: The phone.
    """
    with Session(engine) as session, session.begin():
        session.execute(
            delete(RemoteControlPhoneModel).where(
                RemoteControlPhoneModel.username == username, RemoteControlPhoneModel.phone_id == phone_id
            )
        )


def forget(engine: Engine, username: str) -> None:
    """Turn phone control off and remove each phone, for a sign-out or another account.

    Args:
        engine: The local database.
        username: The local user.
    """
    with Session(engine) as session, session.begin():
        _limits_row(session, username).enabled = False
        dialog_proof.drop_all(username)
        session.execute(delete(RemoteControlPhoneModel).where(RemoteControlPhoneModel.username == username))
