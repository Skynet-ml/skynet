"""Store the limits of phone control and say yes or no to each phone command (SKY-1739).

:func:`check` is the one place that decides. It reads the limits from the local
database for each command, so a limit that the person lowers holds at once. It
raises for a refusal, so a caller cannot miss the answer.

Each function that lowers a limit works at once. Each one that turns something
on returns a :class:`~.dialog_proof.WaitingChange`, and only :func:`confirm` with
the proof of the person's answer stores it.
"""

from __future__ import annotations

import os
import stat
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...config import settings
from ...remote_control.pairing import PairedPhone, PhoneRequest
from ...remote_control.protocol import Command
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
from .private_files import is_private_name

SwitchedGroup = Literal["terminal", "files", "git", "route"]
SWITCHED_GROUPS: tuple[SwitchedGroup, ...] = ("terminal", "files", "git", "route")
Switch = Literal["enabled", "all_chats", "full_access", "terminal", "files", "git", "route", "session_approval"]

# These need only phone control. The empty group is the question for the state of a command. ``earlier_result`` answers
# it before the limits, so the answer does not wait for this module. It has only the phone's own commands, with no text.
# Any other group is closed, also one that this module does not know yet.
_OPEN_GROUPS = frozenset({"", "chats", "new_chat", "controls", "changes", "tasks", "attachments"})
# From narrow to wide.
_MODES = (ChatMode.SUPERVISED, ChatMode.AUTO_ACCEPT_EDITS, ChatMode.AUTO, ChatMode.FULL_ACCESS)
Reason = Literal["off", "phone", "group", "session_approval", "chat", "folder", "mode"]
_BIDI_CONTROLS = frozenset({"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"})


class LimitError(Exception):
    """Refuse a phone command because of a limit.

    The phone gets only the code ``not_allowed``. ``reason`` is for the computer, because it can tell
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


class PairingEndedError(Exception):
    """The pairing ended before the answer of the person, or it gives another phone. Nothing is stored."""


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

    Args:
        root: The real path that the person approved.
        folder: The absolute path to look for. Its last parts may be missing.

    Returns:
        False when :func:`path_in` finds no way.
    """
    return path_in(root, folder) is not None


def path_in(root: str, folder: str) -> str | None:
    """Find the way from an approved folder to a folder that it is or holds now, after links.

    The folders compare by their identity on the disk, not by their text. So letter case counts only on a disk
    where it makes another folder.

    Args:
        root: The real path that the person approved.
        folder: The absolute path to look for. Its last parts may be missing.

    Returns:
        The path with ``/``, empty for the approved folder itself. ``None`` when the folder is not in it, when a link
        replaced the approved folder or a folder above it, and when the disk gives an error.
    """
    if not Path(folder).is_absolute():
        return None
    try:
        # Before anything follows a link: Windows would send the user's login to the server that it leads to.
        check_links(root)
        check_links(folder)
        if os.path.realpath(root) != root:
            return None
        approved = os.lstat(root)
        # Without an identity, two folders of the disk would look the same.
        if not stat.S_ISDIR(approved.st_mode) or not approved.st_ino:
            return None
        real = Path(folder).resolve()
        for step in (real, *real.parents):
            try:
                if os.path.samestat(os.lstat(step), approved):
                    return "" if step == real else real.relative_to(step).as_posix()
            except FileNotFoundError:
                continue
    except (OSError, ValueError, RuntimeError):
        return None
    return None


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

    def folder(self, folder_id: str) -> str | None:
        """Find an approved folder.

        Args:
            folder_id: The id that the phone sent.

        Returns:
            Its path, or ``None``.
        """
        return next((folder.path for folder in self.folders if folder.id == folder_id), None)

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
    phone_id: str,
    command: Command,
    *,
    mode: str | None = None,
    queued_modes: Sequence[str | None] | None = None,
    folder: str | None = None,
) -> Limits:
    """Refuse a phone command that a limit does not allow.

    The rules come from the entry of the command in :data:`~core.remote_control.protocol.COMMANDS`:

    - The chat of the command is always checked when it has one. A command for files or Git needs none.
    - A ``folder_id`` in the body must be an approved folder. A chat does not replace it.
    - A command that works in a chat needs a ``mode`` within the limit. A ``permission_mode`` in the body is
      checked too, for a new chat, a change of the mode and the work after a plan.
    - A command that edits or starts queued messages needs the ``queued_modes`` of all of them within the limit.

    Args:
        engine: The local database.
        username: The local user.
        phone_id: The phone that signed the command.
        command: The command, whose signature, form and time are good.
        mode: The mode of the turn that runs now, also of a turn from the desk, or the mode of a chat that waits.
        queued_modes: The mode that each queued message keeps: of the one message for ``chats.edit_queued`` and
            ``chats.send_queued``, and of all that wait for ``chats.resume_queue``. Without it, these are refused.
        folder: The path of a place that the body names in another way: the clone of the repository of a new chat,
            which needs it, or the start folder of a terminal that is open.

    Returns:
        The limits that allowed the command. :meth:`Limits.folder` gives the path of a folder id.

    Raises:
        LimitError: The command is refused. Do no work.
    """
    spec, body = command.spec, command.body
    with Session(engine) as session:
        limits = _load(session, username)
        chat = session.get(AgentConversationModel, command.chat_id) if command.chat_id else None
    if not limits.enabled:
        raise LimitError("off")
    if all(phone.phone_id != phone_id for phone in limits.phones):
        raise LimitError("phone")
    if spec.group not in _OPEN_GROUPS and spec.group not in limits.groups:
        raise LimitError("group")
    if command.type == "controls.approve_session" and not limits.session_approval:
        raise LimitError("session_approval")
    if command.chat_id and (chat is None or not limits.allows_chat(chat)):
        raise LimitError("chat")
    folders = [folder] if folder is not None or "repository" in body else []
    if "folder_id" in body:
        folders.append(limits.folder(body["folder_id"]))
    if not all(path is not None and limits.allows_folder(path) for path in folders):
        raise LimitError("folder")
    if spec.work and "chat" in spec.ids and not limits.allows_mode(mode):
        raise LimitError("mode")
    one_queued = spec.work and "queued_message_id" in body
    if (one_queued and not queued_modes) or (command.type == "chats.resume_queue" and queued_modes is None):
        raise LimitError("mode")
    if not all(limits.allows_mode(queued) for queued in queued_modes or ()):
        raise LimitError("mode")
    if "permission_mode" in body and not limits.allows_mode(body["permission_mode"]):
        raise LimitError("mode")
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

    The new mode is compared with the mode that holds now. While the switch for ``full_access`` is on, each other
    mode is lower. So it needs no dialog, and it turns the switch off, or it would have no effect.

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
        stored = normalize_mode(row.max_mode) or ChatMode.SUPERVISED
        now = ChatMode.FULL_ACCESS if row.full_access else stored
        if _MODES.index(mode) > _MODES.index(now):
            return dialog_proof.ask(username, Change("raise_mode", (("mode", mode.value),)))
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
            # The lock: without it, two calls at one time both insert the row, and one of them fails.
            _limits_row(session, username)
            session.merge(RemoteControlChatModel(conversation_id=conversation_id, username=username, allowed=False))
        elif not limits.chats.get(conversation_id, limits.all_chats):
            shown = "".join(char for char in title if _is_plain(char))
            return dialog_proof.ask(username, Change("allow_chat", (("chat_id", conversation_id), ("title", shown))))
    return None


def allow_started_chat(session: Session, row: AgentConversationModel) -> None:
    """Put a chat that a phone starts on the phone, also while "all chats" is off.

    It needs no dialog: the phone made all that is in the chat. The caller commits both rows together. No HTTP
    route may reach this function.

    Args:
        session: The open session that creates the chat.
        row: The new chat, which is not in the database yet.

    Raises:
        ValueError: The chat is not new. Only the person can put such a chat on the phone.
    """
    if row not in session.new:
        raise ValueError("Only a new chat goes on the phone with no question.")
    # Both are an insert. So the id of a stored chat, or of a chat with a choice of the person, fails the commit.
    session.add(RemoteControlChatModel(conversation_id=row.id, username=row.username, allowed=True))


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
    if kind != "clones" and any(is_private_name(part) for part in Path(real).parts):
        raise FolderRefusedError("This folder is private, or it is inside a private folder.")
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


def ask_phone(
    engine: Engine,
    username: str,
    request: PhoneRequest,
    *,
    allow: Callable[[], PairedPhone],
    refuse: Callable[[], None] | None = None,
) -> WaitingChange:
    """Ask the person to allow a phone. The pairing code calls this; no route does.

    The change has no key. The id of a phone comes from its two keys, so an answer for the id is one for the keys.

    Args:
        engine: The local database.
        username: The local user.
        request: What the pairing gives before the answer.
        allow: Ends the pairing and gives the phone. :func:`confirm` calls it one time, after a correct proof. It
            keeps the message for the phone: send that only after :func:`confirm` returned.
        refuse: Tells the phone that it is not paired. It runs one time when the change ends and no phone is stored,
            also after ``allow`` ran or raised. It must not wait and must not use the database.

    Returns:
        The change that waits for the person.

    Raises:
        LimitError: Phone control is off. ``refuse`` does not run.
        NoDialogError: The desktop app gave no secret. ``refuse`` does not run.
    """
    fields = (("phone_id", request.phone_id), ("name", request.phone_name), ("digits", request.digits))
    with Session(engine) as session, session.begin():
        # Under the lock, so that no question comes in just after "Turn off" ended all of them.
        if not _limits_row(session, username).enabled:
            raise LimitError("off")
        return dialog_proof.ask(username, Change("allow_phone", fields), allow=allow, refuse=refuse)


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
        PairingEndedError: The pairing ended, or it gives another phone than the person saw.
        PhoneKnownError: The phone is paired with other keys.
    """
    waiting = None
    try:
        with Session(engine) as session, session.begin():
            # First the lock, then the proof: a sign-out at the same time removes what this stores, or ends the change.
            row = _limits_row(session, username)
            waiting = dialog_proof.take(username, change_id, proof)
            _store(session, username, row, waiting)
    except Exception:
        # Also for a failed commit: then the phone is not stored, although the pairing said "allow".
        if waiting is not None:
            waiting.tell_refused()
        raise
    return waiting.change


def _store(session: Session, username: str, row: RemoteControlLimitsModel, waiting: WaitingChange) -> None:
    """Write one change that the person allowed.

    Args:
        session: An open transaction.
        username: The local user.
        row: The locked limits of the user.
        waiting: The change.

    Raises:
        ValueError: No action has this name.
    """
    change = waiting.change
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
        _add_phone(session, username, waiting)
    else:
        raise ValueError(change.action)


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


def _add_phone(session: Session, username: str, waiting: WaitingChange) -> None:
    """End the pairing and store its phone.

    Args:
        session: An open transaction.
        username: The local user.
        waiting: The change that the person allowed.

    Raises:
        PairingEndedError: The pairing ended, or it gives another phone than the person saw.
        PhoneKnownError: The phone id has other keys already.
    """
    values = dict(waiting.change.fields)
    if waiting.allow is None:
        raise PairingEndedError
    try:
        phone = waiting.allow()
    except Exception as exc:
        raise PairingEndedError from exc
    if (phone.phone_id, phone.name) != (values["phone_id"], values["name"]):
        raise PairingEndedError
    keys = (phone.device_key, phone.command_key)
    known = session.get(RemoteControlPhoneModel, (username, phone.phone_id))
    if known is not None and (known.device_public_key, known.command_public_key) != keys:
        raise PhoneKnownError
    session.merge(
        RemoteControlPhoneModel(
            username=username,
            phone_id=phone.phone_id,
            name=phone.name,
            device_public_key=phone.device_key,
            command_public_key=phone.command_key,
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
