"""Tests for the limits of phone control, the proof of a dialog, the private files and the command log (SKY-1739).

The keys are made for each test. The last tests need a disposable PostgreSQL database in
``APP_BUDGET_TEST_DB_URL``. They work in their own schema and drop it. Never point the URL at staging or production.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, inspect, select, text, update
from sqlalchemy.orm import Session

from ...config import Settings, app_env, settings
from ...remote_control import protocol
from ...remote_control.pairing import (
    ComputerPairing,
    PairedPhone,
    PhoneRequest,
    RemoteControlError,
    phone_id_for,
    read_base64,
)
from ...remote_control.protocol import COMMANDS, STATUS, Code, Command, ExpiredCommand, Result, earlier_result
from ...remote_control.tests import test_pairing, test_protocol
from ...storage.models import (
    AgentConversationModel,
    Base,
    RemoteControlCommandModel,
    RemoteControlLimitsModel,
    RemoteControlPhoneModel,
)
from ..chat_providers.base import ChatMode
from ..remote import command_log, dialog_proof, policy
from ..remote.dialog_proof import Change, WaitingChange
from ..remote.policy import LimitError
from ..remote.private_files import PrivateFileError, is_private_file, is_private_name, open_shown

USER = "local@skynet.local"
TEST_SECRET = "ab" * 32
TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
needs_postgres = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)
_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "agent_conversations",
        "remote_control_limits",
        "remote_control_folders",
        "remote_control_chats",
        "remote_control_phones",
        "remote_control_commands",
    )
]


def make_key() -> bytes:
    """Make a public key for one test.

    Returns:
        The 65 bytes of a P-256 point.
    """
    point = ec.generate_private_key(ec.SECP256R1()).public_key()
    return point.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


KEYS = (make_key(), make_key())
PHONE = phone_id_for(*KEYS)


def prove(waiting: WaitingChange, secret: str = TEST_SECRET) -> str:
    """Answer a dialog as the desktop main process does.

    Args:
        waiting: The change.
        secret: The key as hex digits.

    Returns:
        The proof.
    """
    return hmac.new(bytes.fromhex(secret), dialog_proof.canonical(waiting), hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def secrets_file(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Generator[Path]:
    """Give the backend a secrets file with a test key, and start with no waiting change.

    Args:
        tmp_path_factory: Makes a folder that no other test uses.
        monkeypatch: Pytest monkeypatch.

    Yields:
        The file.
    """
    file = tmp_path_factory.mktemp("secrets") / "stack-secrets.json"
    file.write_text(json.dumps({dialog_proof.SECRET_KEY: TEST_SECRET}), encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(file))
    dialog_proof.drop_all(USER)
    yield file
    dialog_proof.drop_all(USER)


@pytest.fixture(autouse=True)
def vault_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the backend a vault key, as local mode always has one."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Return a database file, so that two threads have two connections.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        The engine.
    """
    made = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(made, tables=_TABLES)
    return made


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Make a folder that a person can approve.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        Its real path.
    """
    folder = tmp_path.resolve() / "project"
    folder.mkdir()
    return folder


def _agree(engine: Engine, waiting: WaitingChange | None) -> None:
    """Allow a change.

    Args:
        engine: The database.
        waiting: The change, which must exist.
    """
    assert waiting is not None
    policy.confirm(engine, USER, waiting.id, prove(waiting))


def _add_chat(engine: Engine, chat_id: str, **fields: Any) -> None:
    """Store a chat.

    Args:
        engine: The database.
        chat_id: Its id.
        fields: Its other columns.
    """
    with Session(engine) as session, session.begin():
        session.add(AgentConversationModel(id=chat_id, **{"username": USER, "title": "Chat", **fields}))


def _paired(keys: tuple[bytes, bytes] = KEYS, name: str = "Test phone") -> PairedPhone:
    """Make what the pairing gives after "Allow".

    Args:
        keys: The device key and the command key of the phone.
        name: The name of the phone.

    Returns:
        The phone.
    """
    return PairedPhone(phone_id_for(*keys), name, "account", *keys)


def _request(phone: PairedPhone) -> PhoneRequest:
    """Make what the pairing gives before "Allow".

    Args:
        phone: The phone.

    Returns:
        The request, which has no key.
    """
    return PhoneRequest(phone.phone_id, phone.name, "000042", "reveal")


def _pair(engine: Engine, keys: tuple[bytes, bytes] = KEYS) -> str:
    """Pair a phone. Phone control must be on.

    Args:
        engine: The database.
        keys: The device key and the command key of the phone.

    Returns:
        The id of the phone.
    """
    phone = _paired(keys)
    _agree(engine, policy.ask_phone(engine, USER, _request(phone), allow=lambda: phone))
    return phone.phone_id


@pytest.fixture
def ready(engine: Engine, project: Path) -> Engine:
    """Turn phone control on with one phone, one approved folder and the chat ``in`` in it.

    Args:
        engine: The database.
        project: The folder.

    Returns:
        The engine.
    """
    _agree(engine, policy.set_switch(engine, USER, "enabled", True))
    _pair(engine)
    _agree(engine, policy.ask_folder(USER, str(project)))
    _add_chat(engine, "in", repo_provider="local", repo_path=str(project))
    return engine


def _command(
    command: str,
    chat: str | None = None,
    command_id: str = "command-1",
    command_id_asked: str | None = None,
    **changes: Any,
) -> Command:
    """Read a command as the computer gets it from the phone, with a good signature.

    Args:
        command: The type.
        chat: The chat. The default is ``in`` for a command that needs one, else none.
        command_id: Any text. The command gets an id made from it.
        command_id_asked: The id in the body of the status command, whose name is taken here.
        changes: Fields of the body that are not as in the sample. ``None`` leaves a field out.

    Returns:
        The command.
    """
    spec = COMMANDS[command]
    phone = test_protocol.phone
    body = {name: value for name, value in {**phone.sample(spec.body), **changes}.items() if value is not None}
    if command_id_asked is not None:
        body["command_id"] = command_id_asked
    ids = {name: phone.IDS[name] for name in spec.ids}
    ids["chat"] = chat if chat is not None else ("in" if "chat" in spec.ids else "")
    number = hashlib.sha256(command_id.encode()).digest()[:16]
    return test_protocol.read(command, phone.command(command, body, ids=ids, command_id=number))


def _reason(
    engine: Engine,
    command: str,
    chat: str | None = None,
    *,
    phone_id: str = PHONE,
    mode: str | None = "supervised",
    queued_modes: Sequence[str | None] | None = ("supervised",),
    folder: str | None = None,
    **changes: Any,
) -> str | None:
    """Ask the policy.

    Args:
        engine: The database.
        command: The command.
        chat: Its chat, see :func:`_command`.
        phone_id: The phone.
        mode: The mode of the chat.
        queued_modes: The mode of each queued message that the command can start or edit.
        folder: The path of a place without a folder id.
        changes: Fields of the body.

    Returns:
        The reason of the refusal, or ``None`` when the command may run.
    """
    try:
        policy.check(
            engine,
            USER,
            phone_id,
            _command(command, chat, **changes),
            mode=mode,
            queued_modes=queued_modes,
            folder=folder,
        )
    except LimitError as refused:
        return refused.reason
    return None


def _folder_id(engine: Engine) -> str:
    """Return the id of the first approved folder.

    Args:
        engine: The database.

    Returns:
        The id.
    """
    return policy.read_limits(engine, USER).folders[0].id


def test_each_limit_starts_at_its_lowest_value(engine: Engine) -> None:
    """A new computer allows nothing."""
    limits = policy.read_limits(engine, USER)
    assert (limits.enabled, limits.full_access, limits.session_approval) == (False, False, False)
    assert limits.highest_mode() is ChatMode.SUPERVISED
    assert (limits.groups, limits.folders, limits.phones) == (frozenset(), (), ())
    assert {_reason(engine, command) for command in COMMANDS} == {"off"}


def test_each_command_of_the_protocol_passes_with_all_limits_open(ready: Engine) -> None:
    """The policy knows each command of the one table, and refuses each switched group when its switch is off."""
    folder = _folder_id(ready)
    fields = {name: {"folder_id": folder} for name, spec in COMMANDS.items() if "folder_id" in spec.body["properties"]}
    for name, spec in COMMANDS.items():
        wanted = "group" if spec.group in policy.SWITCHED_GROUPS else None
        wanted = "session_approval" if name == "controls.approve_session" else wanted
        assert _reason(ready, name, **fields.get(name, {})) == wanted, name
    for switch in (*policy.SWITCHED_GROUPS, "session_approval"):
        _agree(ready, policy.set_switch(ready, USER, switch, True))
    for name in COMMANDS:
        assert _reason(ready, name, **fields.get(name, {})) is None, name


def test_the_group_of_the_status_command_opens_nothing_more(ready: Engine) -> None:
    """``earlier_result`` answers this command before the limits. A caller that asks the limits gets the basic ones."""
    assert COMMANDS[STATUS].group == ""
    assert _reason(ready, STATUS) is None
    assert _reason(ready, STATUS, phone_id="other") == "phone"
    policy.set_switch(ready, USER, "enabled", False)
    assert _reason(ready, STATUS) == "off"


def test_a_group_that_the_policy_does_not_know_is_refused(ready: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A later command group is closed until somebody decides its limit."""
    command = _command("chats.list")
    monkeypatch.setitem(COMMANDS, "chats.list", replace(COMMANDS["chats.list"], group="new_group"))
    with pytest.raises(LimitError, match="group"):
        policy.check(ready, USER, PHONE, command)


@pytest.mark.parametrize("command", [name for name, spec in COMMANDS.items() if spec.group == "attachments"])
def test_a_file_can_come_before_its_chat(ready: Engine, command: str) -> None:
    """A file for a new chat has no chat yet. A chat that is given is checked."""
    assert _reason(ready, command) is None
    assert _reason(ready, command, "in") is None
    assert _reason(ready, command, "missing") == "chat"
    policy.set_chat(ready, USER, "in", False)
    assert _reason(ready, command, "in") == "chat"
    assert _reason(ready, command, phone_id="other") == "phone"
    policy.set_switch(ready, USER, "enabled", False)
    assert _reason(ready, command) == "off"


def test_the_chat_list_can_be_followed_with_no_chat(ready: Engine) -> None:
    """The list needs only phone control and a paired phone. The handler asks for each chat in it."""
    assert COMMANDS["chats.follow_list"].ids == COMMANDS["chats.follow_list"].optional_ids == ()
    assert _reason(ready, "chats.follow_list") is None
    assert _reason(ready, "chats.follow_list", phone_id="other") == "phone"
    policy.set_switch(ready, USER, "enabled", False)
    assert _reason(ready, "chats.follow_list") == "off"


@pytest.mark.parametrize("command", ["git.status", "git.diff"])
def test_a_git_diff_has_the_limits_of_a_git_status(ready: Engine, command: str) -> None:
    """Both need the switch for Git and an approved folder. They start no work, so no mode counts."""
    folder = _folder_id(ready)
    assert _reason(ready, command, folder_id=folder) == "group"
    _agree(ready, policy.set_switch(ready, USER, "files", True))
    assert _reason(ready, command, folder_id=folder) == "group"
    _agree(ready, policy.set_switch(ready, USER, "git", True))
    assert _reason(ready, command, folder_id=folder, mode=None) is None
    assert _reason(ready, command, folder_id="unknown") == "folder"
    assert _reason(ready, command, "missing", folder_id=folder) == "chat"


def test_a_chat_in_an_approved_folder_works_until_phone_control_is_off(ready: Engine) -> None:
    """Turn off, and the removal of the phone, hold for the next command."""
    assert _reason(ready, "chats.open", "in") is None
    assert _reason(ready, "chats.open", "in", phone_id="other") == "phone"
    policy.remove_phone(ready, USER, PHONE)
    assert _reason(ready, "chats.list") == "phone"
    policy.set_switch(ready, USER, "enabled", False)
    assert _reason(ready, "chats.list") == "off"


def test_a_chat_that_is_taken_out_is_refused(ready: Engine) -> None:
    """Take out needs no dialog. To put the chat back needs one."""
    assert policy.set_chat(ready, USER, "in", False) is None
    assert _reason(ready, "chats.stop", "in") == "chat"
    _agree(ready, policy.set_chat(ready, USER, "in", True))
    assert _reason(ready, "chats.stop", "in") is None


def test_only_chosen_chats(ready: Engine, project: Path) -> None:
    """With chosen chats, a new chat is not on the phone. A chat that was taken out stays out for all chats."""
    _add_chat(ready, "new", repo_provider="local", repo_path=str(project))
    policy.set_chat(ready, USER, "in", False)
    assert policy.set_switch(ready, USER, "all_chats", False) is None
    assert _reason(ready, "chats.open", "new") == "chat"
    _agree(ready, policy.set_chat(ready, USER, "new", True))
    assert _reason(ready, "chats.open", "new") is None
    _agree(ready, policy.set_switch(ready, USER, "all_chats", True))
    assert _reason(ready, "chats.open", "in") == "chat"


def test_a_chat_outside_the_folders_is_refused(ready: Engine, project: Path, tmp_path: Path) -> None:
    """Another folder, a link to a folder outside, a name with the same start, no folder, and another user."""
    outside = tmp_path / "project-two"
    outside.mkdir()
    (project / "link").symlink_to(outside)
    (project / "below").mkdir()
    (tmp_path / "way-in").symlink_to(project)
    for chat_id, fields in {
        "outside": {"repo_provider": "local", "repo_path": str(outside)},
        "link": {"repo_provider": "local", "repo_path": str(project / "link")},
        "dots": {"repo_provider": "local", "repo_path": f"{project}/../project-two"},
        "relative": {"repo_provider": "local", "repo_path": "project"},
        "none": {},
        "gitlab": {"repo_provider": "gitlab", "repository": "a/b"},
        "other-user": {"repo_provider": "local", "repo_path": str(project), "username": "other"},
    }.items():
        _add_chat(ready, chat_id, **fields)
        assert _reason(ready, "chats.open", chat_id) == "chat", chat_id
    assert _reason(ready, "chats.open", "missing") == "chat"
    for chat_id, folder in {"below": project / "below", "way-in": tmp_path / "way-in"}.items():
        _add_chat(ready, chat_id, repo_provider="local", repo_path=str(folder))
        assert _reason(ready, "chats.open", chat_id) is None, chat_id


def test_a_link_that_replaces_an_approved_folder_is_refused(ready: Engine, project: Path, tmp_path: Path) -> None:
    """The check looks at the disk each time, also at the folders above the approved one."""
    outside = tmp_path / "outside"
    outside.mkdir()
    project.rename(tmp_path / "moved")
    assert _reason(ready, "chats.open", "in") == "chat"
    project.symlink_to(outside)
    assert _reason(ready, "chats.open", "in") == "chat"

    parent = tmp_path / "parent"
    (parent / "code").mkdir(parents=True)
    _agree(ready, policy.ask_folder(USER, str((parent / "code").resolve())))
    _add_chat(ready, "deep", repo_provider="local", repo_path=str(parent / "code"))
    assert _reason(ready, "chats.open", "deep") is None
    parent.rename(tmp_path / "parent-moved")
    (outside / "code").mkdir()
    parent.symlink_to(outside)
    assert _reason(ready, "chats.open", "deep") == "chat"


def test_folders_compare_by_identity_and_not_by_text(tmp_path: Path) -> None:
    """Two names that differ only in case are one folder only when the disk says so."""
    lower, upper = tmp_path.resolve() / "code", tmp_path.resolve() / "CODE"
    lower.mkdir()
    same = upper.exists()
    if not same:
        upper.mkdir()
    assert policy._holds(str(lower), str(upper)) is same


def test_a_clone_needs_the_entry_for_clones(ready: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chat of a GitHub repository works in its clone, which only the entry for clones approves."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    (tmp_path / "state" / "clones" / "a" / "b").mkdir(parents=True)
    _add_chat(ready, "clone", repo_provider="github", repository="a/b")
    assert _reason(ready, "chats.open", "clone") == "chat"
    _agree(ready, policy.ask_folder(USER, None))
    assert _reason(ready, "chats.open", "clone") is None
    entry = next(folder for folder in policy.read_limits(ready, USER).folders if folder.kind == "clones")
    policy.remove_folder(ready, USER, entry.id)
    assert _reason(ready, "chats.open", "clone") == "chat"


def test_folders_that_no_person_can_approve(tmp_path: Path) -> None:
    """The home folder, the root, a missing folder, a relative path and a name that turns the text direction."""
    turned = tmp_path / "a\u202eb"
    turned.mkdir()
    for path in (str(Path.home()), "/", str(tmp_path / "missing"), "project", str(turned)):
        with pytest.raises(policy.FolderRefusedError):
            policy.ask_folder(USER, path)


@pytest.mark.parametrize("name", [".git", ".SSH", ".aws/more", ".env.d"])
def test_no_person_can_approve_a_private_folder(tmp_path: Path, name: str) -> None:
    """Below such a folder, a private file has a plain name such as ``config``."""
    folder = tmp_path / "project" / name
    folder.mkdir(parents=True)
    with pytest.raises(policy.FolderRefusedError):
        policy.ask_folder(USER, str(folder))


def test_the_dialog_shows_the_real_folder(engine: Engine, project: Path, tmp_path: Path) -> None:
    """A link shows its target. A link that comes before the answer ends the change."""
    (tmp_path / "link").symlink_to(project)
    waiting = policy.ask_folder(USER, str(tmp_path / "link"))
    assert waiting.change.fields == (("kind", "folder"), ("path", str(project)))
    project.rename(tmp_path / "moved")
    project.symlink_to(tmp_path)
    with pytest.raises(policy.FolderRefusedError):
        policy.confirm(engine, USER, waiting.id, prove(waiting))
    assert policy.read_limits(engine, USER).folders == ()


@pytest.mark.parametrize("group", policy.SWITCHED_GROUPS)
def test_each_group_has_its_own_switch(ready: Engine, group: policy.SwitchedGroup) -> None:
    """A group is off until the person turns on this one, and off again at once."""
    commands = [name for name, spec in COMMANDS.items() if spec.group in policy.SWITCHED_GROUPS]
    folder = _folder_id(ready)
    _agree(ready, policy.set_switch(ready, USER, group, True))
    for command in commands:
        fields = {"folder_id": folder} if "folder_id" in COMMANDS[command].body["properties"] else {}
        wanted = None if COMMANDS[command].group == group else "group"
        assert _reason(ready, command, **fields) == wanted, command
    assert policy.set_switch(ready, USER, group, False) is None
    assert {_reason(ready, command) for command in commands} == {"group"}


def test_files_and_git_need_an_approved_folder_and_no_chat(ready: Engine, tmp_path: Path) -> None:
    """The protocol binds these commands to a folder id. A chat is optional, does not replace the folder, and is checked."""
    folder = _folder_id(ready)
    for group in ("files", "git", "terminal"):
        _agree(ready, policy.set_switch(ready, USER, group, True))
    named = [name for name, spec in COMMANDS.items() if "folder_id" in spec.body["properties"]]
    assert {COMMANDS[name].group for name in named} == {"files", "git", "terminal", "new_chat"}
    for name in named:
        assert _reason(ready, name, folder_id="unknown") == "folder", name
        assert _reason(ready, name, folder_id=folder) is None, name
        if "chat" in COMMANDS[name].optional_ids:
            assert _reason(ready, name, "in", folder_id="unknown") == "folder", name
            assert _reason(ready, name, "in", folder_id=folder) is None, name
            assert _reason(ready, name, "missing", folder_id=folder) == "chat", name
    assert _reason(ready, "terminal.input", folder=str(tmp_path)) == "folder"
    policy.remove_folder(ready, USER, folder)
    assert {_reason(ready, name, folder_id=folder) for name in named} == {"folder"}


def test_a_new_chat_in_a_repository_needs_its_clone(ready: Engine, project: Path, tmp_path: Path) -> None:
    """The caller must give the path of the clone. Without it the policy refuses."""
    changes: dict[str, Any] = {"folder_id": None, "repository": {"repository_id": "r-1", "branch": "main"}}
    assert _reason(ready, "new_chat.start", **changes) == "folder"
    assert _reason(ready, "new_chat.start", folder=str(tmp_path), **changes) == "folder"
    assert _reason(ready, "new_chat.start", folder=str(project), **changes) is None


MODE_NAMES = {
    "supervised": 0,
    "ask": 0,
    "auto_accept_edits": 1,
    "auto": 2,
    "auto_safe": 2,
    "full_access": 3,
    "yolo": 3,
}


@pytest.mark.parametrize("limit", range(4))
def test_each_mode_and_each_old_name_follows_the_limit(ready: Engine, limit: int) -> None:
    """Work in a wider mode is refused. Follow, deny, take back and stop still work."""
    if limit in (1, 2):
        _agree(ready, policy.set_max_mode(ready, USER, policy._MODES[limit]))
    if limit == 3:
        _agree(ready, policy.set_switch(ready, USER, "full_access", True))
    _agree(ready, policy.set_switch(ready, USER, "session_approval", True))
    folder = _folder_id(ready)
    work = [name for name, spec in COMMANDS.items() if spec.work and name != "new_chat.start"]
    assert {"chats.send", "chats.steer", "chats.approve", "chats.answer", "chats.compact"} < set(work)
    for mode, width in MODE_NAMES.items():
        wanted = None if width <= limit else "mode"
        for command in work:
            assert _reason(ready, command, mode=mode) == wanted, (command, mode)
        for command in ("chats.follow", "chats.deny", "chats.take_back", "chats.stop", "tasks.stop"):
            assert _reason(ready, command, mode=mode) is None
        if mode in policy._MODES:
            # A new chat has no mode that runs, so only the mode that the phone asks for counts.
            asked = {"permission_mode": mode}
            assert _reason(ready, "new_chat.start", mode=None, folder_id=folder, **asked) == wanted
            assert _reason(ready, "controls.permission_mode", mode=None, **asked) == wanted
            assert _reason(ready, "controls.answer_plan", **asked) == wanted


@pytest.mark.parametrize("command", ["chats.edit_queued", "chats.send_queued", "chats.resume_queue"])
@pytest.mark.parametrize("limit", [ChatMode.SUPERVISED, ChatMode.AUTO])
def test_a_queued_message_with_a_wider_mode_is_refused(ready: Engine, command: str, limit: ChatMode) -> None:
    """A message keeps its own mode. The phone cannot change or start one above the limit, also in a narrow chat."""
    if limit is not ChatMode.SUPERVISED:
        _agree(ready, policy.set_max_mode(ready, USER, limit))
    for mode, width in MODE_NAMES.items():
        wanted = None if width <= policy._MODES.index(limit) else "mode"
        assert _reason(ready, command, queued_modes=[mode]) == wanted, mode
        # A narrow message does not open a chat that runs in a wide mode.
        assert _reason(ready, command, mode=mode) == wanted, mode
    # The caller must name the modes, or the policy refuses. A mode that is not known is too wide.
    assert _reason(ready, command, queued_modes=None) == "mode"
    assert _reason(ready, command, queued_modes=[None]) == "mode"


def test_the_queue_goes_on_only_when_each_message_is_within_the_limit(ready: Engine) -> None:
    """One wide message holds the whole queue. An empty queue has nothing to refuse, but an edit needs its message."""
    resume = "chats.resume_queue"
    assert _reason(ready, resume, queued_modes=["supervised", "ask"]) is None
    assert _reason(ready, resume, queued_modes=["supervised", "auto", "supervised"]) == "mode"
    assert _reason(ready, resume, queued_modes=[]) is None
    for command in ("chats.edit_queued", "chats.send_queued"):
        assert _reason(ready, command, queued_modes=[]) == "mode"
    # To take a message back starts nothing.
    assert _reason(ready, "chats.take_back", mode="full_access", queued_modes=None) is None


@pytest.mark.parametrize("mode", [None, "", "AUTO", "unknown"])
def test_an_unknown_mode_is_refused(ready: Engine, mode: str | None) -> None:
    """The policy never guesses a mode, also with full access on."""
    _agree(ready, policy.set_switch(ready, USER, "full_access", True))
    assert _reason(ready, "chats.send", mode=mode) == "mode"
    assert _reason(ready, "controls.answer_plan", mode=mode, permission_mode=None) == "mode"


@pytest.mark.parametrize("stored", ["supervised", "auto_accept_edits", "auto"])
@pytest.mark.parametrize("lower", ["supervised", "auto_accept_edits", "auto"])
def test_each_mode_is_lower_than_full_access(ready: Engine, stored: str, lower: str) -> None:
    """With full access on, each other mode needs no dialog, holds at once and turns the switch off."""
    if stored != "supervised":
        _agree(ready, policy.set_max_mode(ready, USER, ChatMode(stored)))
    _agree(ready, policy.set_switch(ready, USER, "full_access", True))
    assert policy.set_max_mode(ready, USER, ChatMode(lower)) is None
    limits = policy.read_limits(ready, USER)
    assert (limits.full_access, limits.highest_mode()) == (False, ChatMode(lower))
    assert policy.set_switch(ready, USER, "full_access", True) is not None


def test_a_higher_mode_needs_a_dialog(ready: Engine) -> None:
    """The present mode and a lower one do not. Full access has only its own switch."""
    _agree(ready, policy.set_max_mode(ready, USER, ChatMode.AUTO_ACCEPT_EDITS))
    assert policy.set_max_mode(ready, USER, ChatMode.AUTO_ACCEPT_EDITS) is None
    assert policy.set_max_mode(ready, USER, ChatMode.AUTO) is not None
    assert policy.read_limits(ready, USER).highest_mode() is ChatMode.AUTO_ACCEPT_EDITS
    assert policy.set_max_mode(ready, USER, ChatMode.SUPERVISED) is None
    assert policy.set_max_mode(ready, USER, ChatMode.AUTO_ACCEPT_EDITS) is not None
    with pytest.raises(ValueError, match="own switch"):
        policy.set_max_mode(ready, USER, ChatMode.FULL_ACCESS)


def test_allow_for_this_session_has_its_own_switch(ready: Engine) -> None:
    """It is off by default."""
    assert _reason(ready, "controls.approve_session") == "session_approval"
    _agree(ready, policy.set_switch(ready, USER, "session_approval", True))
    assert _reason(ready, "controls.approve_session") is None


@pytest.fixture
def switched_on(engine: Engine) -> Engine:
    """Turn phone control on, with no phone.

    Args:
        engine: The database.

    Returns:
        The engine.
    """
    _agree(engine, policy.set_switch(engine, USER, "enabled", True))
    return engine


def test_the_phone_is_stored_with_its_raw_keys(switched_on: Engine) -> None:
    """The change has the id, the name and the digits, and no key. The keys come with "Allow", one time."""
    phone, calls = _paired(), []

    def allow() -> PairedPhone:
        """Count the calls.

        Returns:
            The phone.
        """
        calls.append("allow")
        return phone

    waiting = policy.ask_phone(switched_on, USER, _request(phone), allow=allow, refuse=lambda: calls.append("refuse"))
    assert waiting.change.fields == (("phone_id", PHONE), ("name", "Test phone"), ("digits", "000042"))
    assert "000042" not in repr(waiting)
    with pytest.raises(dialog_proof.WrongProofError):
        policy.confirm(switched_on, USER, waiting.id, "0" * 64)
    assert calls == []
    _agree(switched_on, waiting)
    with pytest.raises(dialog_proof.ChangeEndedError):
        _agree(switched_on, waiting)
    dialog_proof.drop_all(USER)
    assert calls == ["allow"]
    (stored,) = policy.read_limits(switched_on, USER).phones
    assert (stored.phone_id, stored.name) == (PHONE, "Test phone")
    assert (stored.device_public_key, stored.command_public_key) == KEYS
    assert stored.paired_at.tzinfo is not None


def _raise_ended() -> PairedPhone:
    """Act as a pairing whose time is over.

    Raises:
        RemoteControlError: Always.
    """
    raise RemoteControlError("expired")


@pytest.mark.parametrize(
    "allow",
    [_raise_ended, lambda: _paired((make_key(), make_key())), lambda: _paired(name="Other")],
    ids=["expired", "other keys", "other name"],
)
def test_a_pairing_that_ended_stores_nothing(switched_on: Engine, allow: Callable[[], PairedPhone]) -> None:
    """The change is used up, the phone hears "refused", and no phone is stored."""
    refused: list[bool] = []
    waiting = policy.ask_phone(switched_on, USER, _request(_paired()), allow=allow, refuse=lambda: refused.append(True))
    with pytest.raises(policy.PairingEndedError):
        policy.confirm(switched_on, USER, waiting.id, prove(waiting))
    with pytest.raises(dialog_proof.ChangeEndedError):
        policy.confirm(switched_on, USER, waiting.id, prove(waiting))
    assert policy.read_limits(switched_on, USER).phones == ()
    assert refused == [True]


def test_a_failed_write_stores_no_phone(switched_on: Engine) -> None:
    """When the database refuses the row after "Allow", the phone hears "refused"."""
    refused: list[bool] = []
    waiting = policy.ask_phone(
        switched_on, USER, _request(_paired()), allow=_paired, refuse=lambda: refused.append(True)
    )

    def fail(_session: Session) -> None:
        """Act as a full disk.

        Args:
            _session: The session.

        Raises:
            OSError: Always.
        """
        raise OSError

    event.listen(Session, "before_commit", fail)
    try:
        with pytest.raises(OSError):
            policy.confirm(switched_on, USER, waiting.id, prove(waiting))
    finally:
        event.remove(Session, "before_commit", fail)
    assert policy.read_limits(switched_on, USER).phones == ()
    assert refused == [True]


@pytest.mark.parametrize("end", ["cancel", "off", "sign-out", "too many", "time"])
def test_the_phone_hears_each_refusal_one_time(switched_on: Engine, monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    """Cancel, turn off, sign-out, too many questions and the end of the time all tell the phone."""
    if end == "time":
        monkeypatch.setattr(dialog_proof, "CHANGE_SECONDS", 1)
    told = threading.Event()
    calls: list[bool] = []

    def refuse() -> None:
        """Record the call, and fail as a closed connection does."""
        calls.append(True)
        told.set()
        raise RemoteControlError("closed")

    waiting = policy.ask_phone(switched_on, USER, _request(_paired()), allow=_paired, refuse=refuse)
    if end == "cancel":
        dialog_proof.drop("other", waiting.id)
        assert calls == []
        dialog_proof.drop(USER, waiting.id)
    elif end == "off":
        policy.set_switch(switched_on, USER, "enabled", False)
    elif end == "sign-out":
        policy.forget(switched_on, USER)
    elif end == "too many":
        for _ in range(dialog_proof._WAITING_MAX):
            dialog_proof.ask(USER, Change("turn_on", ()))
    assert told.wait(10)
    dialog_proof.drop_all(USER)
    with pytest.raises(dialog_proof.ChangeEndedError):
        policy.confirm(switched_on, USER, waiting.id, prove(waiting))
    assert calls == [True]
    assert policy.read_limits(switched_on, USER).phones == ()


def test_a_phone_needs_phone_control_on(engine: Engine) -> None:
    """A pairing that ends just after "Turn off" opens no dialog."""
    with pytest.raises(LimitError, match="off"):
        policy.ask_phone(engine, USER, _request(_paired()), allow=_paired)


def test_a_phone_with_other_keys_under_one_id(switched_on: Engine) -> None:
    """The id comes from the keys, so other keys under one id mean that something changed the row."""
    _pair(switched_on)
    with Session(switched_on) as session, session.begin():
        session.execute(update(RemoteControlPhoneModel).values(command_public_key=make_key()))
    changed = policy.read_limits(switched_on, USER).phones
    with pytest.raises(policy.PhoneKnownError):
        _pair(switched_on)
    assert policy.read_limits(switched_on, USER).phones == changed


def test_a_real_pairing(switched_on: Engine) -> None:
    """The computer side of the pairing gives what the policy needs, and the phone accepts the answer."""
    pairing: ComputerPairing = test_pairing.computer()
    phone = test_pairing.vectors.PhonePairing(test_pairing.vectors.SECRET)
    request = pairing.receive_request(phone.request(pairing.offer()))
    phone.digits(request.reveal)
    results = []

    def allow() -> PairedPhone:
        """Keep the message for the phone until the phone is stored.

        Returns:
            The phone.
        """
        paired, result = pairing.allow()
        results.append(result)
        return paired

    _agree(switched_on, policy.ask_phone(switched_on, USER, request, allow=allow))
    phone.finish(results[0], digits_confirmed=True)
    (stored,) = policy.read_limits(switched_on, USER).phones
    assert stored.phone_id == request.phone_id
    assert (stored.device_public_key, stored.command_public_key) == (phone.device_key, phone.command_key)


def test_the_exact_bytes_of_a_proof() -> None:
    """The desktop app builds the same bytes and the same proof. Its test can use this example."""
    waiting = WaitingChange(
        id="change-1",
        username=USER,
        change=Change("raise_mode", (("mode", "auto"),)),
        challenge=bytes(range(32)),
        expires_at=1_800_000_000,
        ends_monotonic=0,
    )
    assert dialog_proof.canonical(waiting) == (
        b"skynet-remote-consent-v1"
        b"\0\0\0\x08change-1\0\0\0\x20" + bytes(range(32)) + b"\0\0\0\x0a1800000000\0\0\0\x0araise_mode"
        b"\0\0\0\x01\0\0\0\x04mode\0\0\0\x04auto"
    )
    # The key is TEST_SECRET. Node's crypto module gave the same values.
    assert prove(waiting) == "28a688d7fad96ed2030f633d3022b95f7e062162fa8166c06356796b9d919f23"
    fields = (("phone_id", "phone-1"), ("name", "\u05d8\u05dc\u05e4\u05d5\u05df"), ("digits", "000042"))
    assert prove(replace(waiting, change=Change("allow_phone", fields))) == (
        "dcccb2c8a646bfaa979a7d3bcc945d60ee38e4a8549f8d3b2906c9e4f6f30383"
    )


def test_a_proof_is_for_one_change_and_one_time(engine: Engine) -> None:
    """Refuse a proof for another change, for other values, with another key, and a second use."""
    first = policy.set_switch(engine, USER, "enabled", True)
    second = policy.set_switch(engine, USER, "enabled", True)
    assert first is not None
    assert second is not None
    assert first.challenge != second.challenge
    other = replace(second, change=Change("turn_on", (("switch", "full_access"),)))
    later = replace(second, expires_at=second.expires_at + 1)
    for proof in (prove(first), prove(other), prove(later), prove(second, "cd" * 32), "", "é"):
        with pytest.raises(dialog_proof.WrongProofError):
            policy.confirm(engine, USER, second.id, proof)
    assert not policy.read_limits(engine, USER).enabled
    with pytest.raises(dialog_proof.ChangeEndedError):
        policy.confirm(engine, "other", second.id, prove(second))
    _agree(engine, second)
    policy.set_switch(engine, USER, "enabled", False)
    for used in (first, second):
        # Turn off also ends the change that still waited.
        with pytest.raises(dialog_proof.ChangeEndedError):
            policy.confirm(engine, USER, used.id, prove(used))
    assert not policy.read_limits(engine, USER).enabled


@pytest.mark.parametrize("clock", ["time", "monotonic"])
def test_an_old_proof_is_refused(engine: Engine, monkeypatch: pytest.MonkeyPatch, clock: str) -> None:
    """A change ends on the first of the two clocks."""
    waiting = policy.set_switch(engine, USER, "enabled", True)
    assert waiting is not None
    now = getattr(time, clock)()
    monkeypatch.setattr(dialog_proof.time, clock, lambda: now + dialog_proof.CHANGE_SECONDS + 1)
    with pytest.raises(dialog_proof.ChangeEndedError):
        policy.confirm(engine, USER, waiting.id, prove(waiting))


def test_two_answers_at_one_time_store_one_change(engine: Engine) -> None:
    """One proof works one time, also in two threads."""
    waiting = dialog_proof.ask(USER, Change("turn_on", (("switch", "enabled"),)))
    gate = threading.Barrier(8)

    def answer(_index: int) -> bool:
        """Use the proof.

        Args:
            _index: The number of the thread.

        Returns:
            Whether it worked.
        """
        gate.wait()
        try:
            dialog_proof.take(USER, waiting.id, prove(waiting))
        except dialog_proof.ChangeEndedError:
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(answer, range(8))) == 1


def test_many_questions_do_not_fill_the_memory() -> None:
    """The oldest question goes away."""
    asked = [dialog_proof.ask(USER, Change("turn_on", ())) for _ in range(dialog_proof._WAITING_MAX + 1)]
    with pytest.raises(dialog_proof.ChangeEndedError):
        dialog_proof.read(USER, asked[0].id)
    assert dialog_proof.read(USER, asked[-1].id) == asked[-1]


@pytest.mark.parametrize(
    "content",
    [
        None,
        "{}",
        "not json",
        "[]",
        *(json.dumps({dialog_proof.SECRET_KEY: key}) for key in ("", "x", "AB" * 32, "ab" * 33)),
    ],
)
def test_with_no_secret_nothing_goes_up(engine: Engine, project: Path, secrets_file: Path, content: str | None) -> None:
    """Without a file with a good key each such change is refused, and turn off still works."""
    waiting = policy.set_switch(engine, USER, "enabled", True)
    assert waiting is not None
    if content is None:
        secrets_file.unlink()
    else:
        secrets_file.write_text(content, encoding="utf-8")
    with pytest.raises(dialog_proof.NoDialogError):
        policy.confirm(engine, USER, waiting.id, prove(waiting))
    with pytest.raises(dialog_proof.NoDialogError):
        policy.set_max_mode(engine, USER, ChatMode.AUTO)
    with pytest.raises(dialog_proof.NoDialogError):
        policy.ask_folder(USER, str(project))
    assert policy.set_switch(engine, USER, "enabled", False) is None


@pytest.mark.parametrize("place", ["environment", "env file"])
def test_the_secret_comes_only_from_the_secrets_file(
    engine: Engine, tmp_path: Path, secrets_file: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """A key in the environment or in a real ``.env`` file is no proof key and no setting."""
    secrets_file.write_text("{}", encoding="utf-8")
    # A library can load the ``.env`` of the checkout into the environment, and that wins over the file.
    monkeypatch.delenv("ADMIN_USERNAMES", raising=False)
    env_file = tmp_path / ".env"
    if place == "environment":
        monkeypatch.setenv(dialog_proof.SECRET_KEY, TEST_SECRET)
    else:
        env_file.write_text(
            f"{dialog_proof.SECRET_KEY}={TEST_SECRET}\nADMIN_USERNAMES=from-env-file\n", encoding="utf-8"
        )
    loaded = Settings(_env_file=env_file if place == "env file" else None)
    # The file is really read.
    assert place == "environment" or loaded.admin_usernames == "from-env-file"
    assert TEST_SECRET not in str({name: getattr(loaded, name) for name in Settings.model_fields})
    with pytest.raises(dialog_proof.NoDialogError):
        policy.set_switch(engine, USER, "enabled", True)
    secrets_file.write_text(json.dumps({dialog_proof.SECRET_KEY: "cd" * 32}), encoding="utf-8")
    waiting = policy.set_switch(engine, USER, "enabled", True)
    assert waiting is not None
    with pytest.raises(dialog_proof.WrongProofError):
        policy.confirm(engine, USER, waiting.id, prove(waiting))
    policy.confirm(engine, USER, waiting.id, prove(waiting, "cd" * 32))


def test_a_sign_out_turns_off_and_removes_the_phones(ready: Engine) -> None:
    """It also ends each change that waits. A chat that was taken out stays out."""
    policy.set_chat(ready, USER, "in", False)
    waiting = policy.set_switch(ready, USER, "git", True)
    assert waiting is not None
    policy.forget(ready, USER)
    limits = policy.read_limits(ready, USER)
    assert (limits.enabled, limits.phones, limits.chats) == (False, (), {"in": False})
    with pytest.raises(dialog_proof.ChangeEndedError):
        policy.confirm(ready, USER, waiting.id, prove(waiting))


PRIVATE = [
    ".env",
    ".env.local",
    ".envrc",
    ".git",
    ".DS_Store",
    "._notes",
    ".ssh",
    ".aws",
    ".gnupg",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
    "id_work",
    "id_rsa.pub",
    "server.pem",
    "server.key",
    "cert.p12",
    "cert.pfx",
]


@pytest.mark.parametrize("name", PRIVATE)
def test_each_private_name_is_refused(tmp_path: Path, name: str) -> None:
    """Letter case, a second spelling and the place in the path do not matter."""
    for form in (
        name,
        name.upper(),
        name.title(),
        f"{name}.",
        f"{name} ",
        f"{name}::$DATA",
        f"{name[:2]}\u200c{name[2:]}",
    ):
        assert is_private_name(form), form
    for path in (name, f"src/{name.upper()}", f"{name}/config"):
        assert is_private_file(tmp_path, path), path


@pytest.mark.parametrize(
    "name", ["main.py", "environment.ts", "README.md", "keys.md", ".gitignore", ".github", "grid_x.py", "key", "ssh"]
)
def test_a_usual_name_is_shown(name: str) -> None:
    """The check does not hide the code of a project."""
    assert not is_private_name(name)


def test_a_colon_does_not_hide_a_key_file() -> None:
    """On macOS a name can hold a colon."""
    assert is_private_name("notes:server.key")


@pytest.mark.parametrize(
    "path", ["", ".", "..", "../x", "a/../b", "/etc/passwd", "a//b", "C:/x", "C:x", "a\\b", "\\\\host\\x", "a\0b"]
)
def test_a_path_that_is_not_plain_is_refused(tmp_path: Path, path: str) -> None:
    """Only a path below the folder is good."""
    assert is_private_file(tmp_path, path)


def test_links_are_refused_and_a_file_opens(tmp_path: Path) -> None:
    """A link to a file, a link to a folder and a pipe do not open. The check also answers for a file that is gone."""
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.txt").write_text("hello")
    (tmp_path / "secret.txt").write_text("secret")
    (root / "file-link").symlink_to(tmp_path / "secret.txt")
    (root / "inside-link").symlink_to(root / "src" / "a.txt")
    (root / "folder-link").symlink_to(tmp_path)
    for path in ("file-link", "inside-link", "folder-link", "folder-link/secret.txt"):
        assert is_private_file(root, path), path
        with pytest.raises(PrivateFileError):
            open_shown(root, path)
    with open_shown(root, "src/a.txt") as file:
        assert file.read() == b"hello"
    assert not is_private_file(root, "src/a.txt")
    assert not is_private_file(root, "src/deleted.txt")
    assert not is_private_file(root, "gone/deleted.txt")
    assert is_private_file(root, "gone/.env")
    assert is_private_file(root, "folder-link/deleted.txt")
    with pytest.raises(PrivateFileError):
        open_shown(root, "src")


def _log(engine: Engine, username: str = USER) -> command_log.StoredCommandLog:
    """Open the log of an account.

    Args:
        engine: The database.
        username: The account.

    Returns:
        The log.
    """
    return command_log.StoredCommandLog(engine, username)


def test_a_repeat_gets_the_first_result(ready: Engine) -> None:
    """The protocol decides with the stored log. The same id from another phone is another command."""
    log, first = _log(ready), _command("chats.send")
    assert earlier_result(log, PHONE, first) is None
    assert earlier_result(log, PHONE, first) == Result(Code.IN_PROGRESS)
    log.finish(PHONE, first.command_id, Result(Code.OK, {"turn_id": "turn-9"}))
    log.finish(PHONE, first.command_id, Result(Code.FAILED))
    assert earlier_result(log, PHONE, first) == Result(Code.OK, {"turn_id": "turn-9"}, repeated=True)
    # A repeat in a new session has another counter and expiry, and the same content.
    assert earlier_result(log, PHONE, replace(first, expires_at=first.expires_at + 5)) is not None
    second = _pair(ready, (make_key(), make_key()))
    assert earlier_result(log, second, first) is None
    with pytest.raises(RemoteControlError, match="removed"):
        log.begin("unknown", _command("chats.send", command_id="command-2"))
    assert log.lookup("unknown", first.command_id, first.content_hash) is None


@pytest.mark.parametrize("finished", [True, False])
def test_the_same_id_with_other_content_is_refused(ready: Engine, finished: bool) -> None:
    """Another text, chat or type under a used id does no work and shows no result."""
    log, first = _log(ready), _command("chats.send")
    assert earlier_result(log, PHONE, first) is None
    if finished:
        log.finish(PHONE, first.command_id, Result(Code.OK, {"turn_id": "turn-9"}))
    for other in (_command("chats.send", text="other"), _command("chats.send", "chat-2"), _command("chats.compact")):
        assert other.command_id == first.command_id
        assert earlier_result(log, PHONE, other) == Result(Code.COMMAND_CHANGED)


def test_nobody_can_guess_a_short_text_from_the_log(ready: Engine) -> None:
    """One typed key has few values. Their hashes are not in the database, also not in another form."""
    typed = _command("terminal.input", "", data="q")
    assert earlier_result(_log(ready), PHONE, typed) is None
    with Session(ready) as session:
        row = session.scalars(select(RemoteControlCommandModel)).one()
        stored = " ".join(str(getattr(row, column.key)) for column in row.__table__.columns)
    digest = read_base64(typed.content_hash)
    for form in (typed.content_hash, digest.hex(), hashlib.sha256(typed.content_hash.encode()).hexdigest()):
        assert form not in stored


def test_the_same_key_two_times_does_not_look_the_same_in_the_log(ready: Engine) -> None:
    """Equal rows would show which letters of a password are equal."""
    for number in ("one", "two"):
        assert earlier_result(_log(ready), PHONE, _command("terminal.input", "", number, data="q")) is None
    with Session(ready) as session:
        assert len(set(session.scalars(select(RemoteControlCommandModel.content_hash)))) == 2


def test_the_log_is_per_account(ready: Engine) -> None:
    """The same phone and command id under another account is a new command, and shows nothing of the first."""
    command = _command("chats.send")
    assert earlier_result(_log(ready), PHONE, command) is None
    _log(ready).finish(PHONE, command.command_id, Result(Code.OK, {"turn_id": "turn-9"}))
    with Session(ready) as session, session.begin():
        session.add(
            RemoteControlPhoneModel(
                username="other",
                phone_id=PHONE,
                name="x",
                device_public_key=KEYS[0],
                command_public_key=KEYS[1],
                paired_at=datetime.now(UTC),
            )
        )
    other = _log(ready, "other")
    assert earlier_result(other, PHONE, command) is None
    other.finish(PHONE, command.command_id, Result(Code.FAILED))
    assert earlier_result(_log(ready), PHONE, command) == Result(Code.OK, {"turn_id": "turn-9"}, repeated=True)
    assert [entry["result"] for entry in command_log.entries(ready, "other")] == ["failed"]


def _status(engine: Engine, asked: Command, phone_id: str = PHONE) -> dict[str, Any]:
    """Ask what became of a command, as the phone does after a lost answer.

    Args:
        engine: The database.
        asked: The command that the phone sent before.
        phone_id: The phone that asks.

    Returns:
        The body of the answer.
    """
    question = _command(STATUS, command_id="question", command_id_asked=asked.command_id)
    answer = earlier_result(_log(engine), phone_id, question)
    assert answer is not None
    assert answer.code == Code.OK
    # What the computer sends must fit the contract.
    protocol._check(dict(answer.body), COMMANDS[STATUS].result)
    return dict(answer.body)


def _run_checked(engine: Engine, command: Command, runs: list[str]) -> Result:
    """Handle a command in the order of the contract: the log, the limits, the work, the result.

    Args:
        engine: The database.
        command: The command.
        runs: Gets the id when the work runs.

    Returns:
        The answer for the phone.
    """
    log = _log(engine)
    earlier = earlier_result(log, PHONE, command)
    if earlier is not None:
        return earlier
    try:
        policy.check(engine, USER, PHONE, command, mode="auto")
        runs.append(command.command_id)
        result = Result(Code.OK, {"turn_id": "turn-9"})
    except LimitError:
        result = Result(Code.NOT_ALLOWED)
    log.finish(PHONE, command.command_id, result)
    return result


def test_a_refused_command_stays_refused_after_the_limit_went_up(
    ready: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer to a refused command is lost. The same id gives the refusal again and never does the work."""
    command, runs = _command("chats.send"), []
    assert _run_checked(ready, command, runs) == Result(Code.NOT_ALLOWED)
    _agree(ready, policy.set_max_mode(ready, USER, ChatMode.AUTO))
    late = ExpiredCommand(command.type, command.command_id, command.content_hash)
    for run_id in (command_log._RUN_ID, "another-process"):
        monkeypatch.setattr(command_log, "_RUN_ID", run_id)
        assert _run_checked(ready, command, runs) == Result(Code.NOT_ALLOWED, repeated=True)
        assert earlier_result(_log(ready), PHONE, late) == Result(Code.NOT_ALLOWED, repeated=True)
        assert _status(ready, command) == {"state": "refused", "code": "not_allowed", "ids": {}}
    assert runs == []
    # The person sends it again, which is a new command.
    fresh = _command("chats.send", command_id="command-2")
    assert _run_checked(ready, fresh, runs).code == Code.OK
    assert runs == [fresh.command_id]


def test_the_status_of_a_command(ready: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone learns each state from the log. The question writes nothing, and needs no vault key."""
    log, command = _log(ready), _command("chats.queue")
    assert _status(ready, command) == {"state": "not_known"}
    assert command_log.entries(ready, USER) == []
    assert log.begin(PHONE, command)
    monkeypatch.setattr(settings, "byok_vault_key", None)
    assert _status(ready, command) == {"state": "running"}
    monkeypatch.setattr(command_log, "_RUN_ID", "another-process")
    assert _status(ready, command) == {"state": "done", "code": "result_unknown", "ids": {}}
    log.finish(PHONE, command.command_id, Result(Code.OK, {"queued_message_id": "queued-1", "text": "SECRET"}))
    assert _status(ready, command) == {"state": "done", "code": "ok", "ids": {"queued_message_id": "queued-1"}}
    assert _status(ready, command, "other") == {"state": "not_known"}
    assert len(command_log.entries(ready, USER)) == 1


def test_the_status_of_a_failure_has_its_reason(ready: Engine) -> None:
    """The reason and a fixed sentence come back. A sentence that is not marked as fixed does not."""
    log, command = _log(ready), _command("chats.send")
    assert log.begin(PHONE, command)
    log.finish(
        PHONE, command.command_id, Result(Code.FAILED, {}, "turn_running", "A turn runs."), message_is_fixed=True
    )
    # The reason comes back with the state, because the protocol reads from it that nothing started.
    wanted = {"state": "refused", "code": "failed", "reason": "turn_running", "message": "A turn runs.", "ids": {}}
    assert _status(ready, command) == wanted
    other = _command("chats.send", command_id="command-2")
    assert log.begin(PHONE, other)
    log.finish(PHONE, other.command_id, Result(Code.FAILED, {}, "turn_running", "SECRET"))
    assert _status(ready, other) == {"state": "refused", "code": "failed", "reason": "turn_running", "ids": {}}
    begun = _command("chats.send", command_id="command-3")
    assert log.begin(PHONE, begun)
    log.finish(PHONE, begun.command_id, Result(Code.FAILED, {}, "error"))
    assert _status(ready, begun) == {"state": "done", "code": "failed", "reason": "error", "ids": {}}


def test_a_late_command_is_not_in_the_log(ready: Engine) -> None:
    """A late command that the log does not know is refused and writes nothing."""
    command = _command("chats.send")
    late = ExpiredCommand(command.type, command.command_id, command.content_hash)
    assert earlier_result(_log(ready), PHONE, late) == Result(Code.EXPIRED)
    assert command_log.entries(ready, USER) == []


def test_after_a_restart_the_result_is_not_known(ready: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that did not end does not run again. A finished one still gives its result."""
    log, open_one, done = _log(ready), _command("chats.send"), _command("chats.send", command_id="command-2")
    assert earlier_result(log, PHONE, open_one) is None
    assert earlier_result(log, PHONE, done) is None
    log.finish(PHONE, done.command_id, Result(Code.OK))
    monkeypatch.setattr(command_log, "_RUN_ID", "another-process")
    for _ in range(2):
        assert earlier_result(_log(ready), PHONE, open_one) == Result(Code.RESULT_UNKNOWN)
    assert earlier_result(_log(ready), PHONE, done) == Result(Code.OK, repeated=True)


def _run_together(engine: Engine) -> list[bool]:
    """Send one command id from eight threads.

    Args:
        engine: The database.

    Returns:
        For each thread, whether it must do the work.
    """
    gate, command = threading.Barrier(8), _command("chats.send")

    def send(_index: int) -> bool:
        """Begin the command.

        Args:
            _index: The number of the thread.

        Returns:
            Whether this thread does the work.
        """
        gate.wait()
        early = earlier_result(_log(engine), PHONE, command)
        assert early in (None, Result(Code.IN_PROGRESS))
        return early is None

    with ThreadPoolExecutor(8) as pool:
        return sorted(pool.map(send, range(8)))


def test_the_same_command_in_many_threads_runs_one_time(ready: Engine) -> None:
    """One thread does the work."""
    assert _run_together(ready) == [False] * 7 + [True]


def test_the_log_keeps_no_text(ready: Engine) -> None:
    """Only the code, a short reason and ids stay. The person sees the phone's name after its removal."""
    log, command = _log(ready), _command("chats.take_back")
    assert log.begin(PHONE, command)
    body = {"text": "SECRET-TEXT", "chat_id": "SECRET TEXT", "turn_id": "turn-9", "task_id": "t-1", "count": 3}
    result = Result(Code.FAILED, body, "branch_exists", "SECRET-TEXT")
    log.finish(PHONE, command.command_id, result, {"folder": "project", "path": "a" * 2000})
    wordy = _command("chats.take_back", command_id="command-2")
    assert log.begin(PHONE, wordy)
    log.finish(PHONE, wordy.command_id, Result(Code.FAILED, {}, "SECRET TEXT"))
    assert earlier_result(log, PHONE, command) == Result(
        Code.FAILED, {"turn_id": "turn-9"}, "branch_exists", repeated=True
    )
    # A handler says when its message is a fixed sentence. Only then a repeat gets it too.
    fixed = _command("chats.take_back", command_id="command-3")
    assert log.begin(PHONE, fixed)
    log.finish(PHONE, fixed.command_id, Result(Code.FAILED, {}, "busy", "x" * 5000), message_is_fixed=True)
    again = earlier_result(log, PHONE, fixed)
    assert again is not None
    assert again.message == "x" * command_log.MESSAGE_MAX
    policy.remove_phone(ready, USER, PHONE)
    with ready.connect() as connection:
        assert "SECRET" not in str(connection.execute(text("SELECT * FROM remote_control_commands")).all())
    _fixed, newest, entry = command_log.entries(ready, USER)
    assert (entry["phone_name"], entry["command"], entry["conversation_id"]) == ("Test phone", "chats.take_back", "in")
    assert (entry["state"], entry["result"]) == ("done", "failed")
    assert entry["detail"] == {"folder": "project", "path": "a" * command_log.DETAIL_MAX}
    assert newest["detail"] is None
    assert datetime.fromisoformat(entry["received_at"] or "").tzinfo is not None


def test_the_clean_up_keeps_90_days_and_each_valid_command(ready: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row goes away after 90 days, but not while its command is valid or was accepted by this process."""
    now = datetime.now(UTC)
    rows = {
        "old": (now - timedelta(days=91), now - timedelta(days=91), "before"),
        "young": (now - timedelta(days=89), now - timedelta(days=89), "before"),
        "valid": (now - timedelta(days=91), now + timedelta(seconds=30), "before"),
        "own": (now - timedelta(days=91), now - timedelta(days=91), command_log._RUN_ID),
    }
    names = {}
    for name, (received, expires, run_id) in rows.items():
        command = _command("chats.send", command_id=name)
        names[command.command_id] = name
        assert _log(ready).begin(PHONE, command)
        with Session(ready) as session, session.begin():
            session.execute(
                update(RemoteControlCommandModel)
                .where(RemoteControlCommandModel.command_id == command.command_id)
                .values(received_at=received, expires_at=expires, run_id=run_id)
            )
    assert {names[str(entry["command_id"])] for entry in command_log.entries(ready, USER)} == {"young", "valid", "own"}
    monkeypatch.setattr(command_log, "_STARTED", time.monotonic() - timedelta(days=91).total_seconds())
    assert {names[str(entry["command_id"])] for entry in command_log.entries(ready, USER)} == {"young", "valid"}


def _fill(engine: Engine, phone_id: str, ages: list[int], **values: Any) -> None:
    """Put old finished commands of a phone into the log.

    Args:
        engine: The database.
        phone_id: The phone.
        ages: The age of each command in minutes, which is also its id.
        values: Columns that differ.
    """
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        for age in ages:
            times = dict.fromkeys(("received_at", "expires_at", "finished_at"), now - timedelta(minutes=age))
            row = {"run_id": "before", "result": "not_allowed", **times, **values}
            names = {"username": USER, "phone_id": phone_id, "command_id": str(age), "phone_name": "x"}
            session.add(RemoteControlCommandModel(content_hash="", command="chats.send", **names, **row))


def _left(engine: Engine, phone_id: str) -> set[str]:
    """Return the ids that the log has of a phone.

    Args:
        engine: The database.
        phone_id: The phone.

    Returns:
        The command ids.
    """
    return {str(row["command_id"]) for row in command_log.entries(engine, USER) if row["phone_id"] == phone_id}


def _check_the_bound(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prove the bound of the log. The engine has phone control on and one phone.

    Args:
        engine: The database.
        monkeypatch: Pytest monkeypatch.
    """
    second = _pair(engine, (make_key(), make_key()))
    monkeypatch.setattr(command_log, "ROWS_MAX", 3)
    _fill(engine, PHONE, [1, 2, 3, 4, 5])
    _fill(engine, PHONE, [90], expires_at=datetime.now(UTC) + timedelta(seconds=30))
    _fill(engine, PHONE, [91], run_id=command_log._RUN_ID, finished_at=None)
    _fill(engine, second, [10, 11, 12])
    assert _left(engine, PHONE) == {"1", "2", "3", "90", "91"}
    # A flood of one phone never takes the entries of another one.
    assert _left(engine, second) == {"10", "11", "12"}
    # All phones that are gone share one bound, so a new pair again and again does not fill the disk.
    policy.remove_phone(engine, USER, second)
    _fill(engine, "gone", [20, 21])
    assert _left(engine, second) | _left(engine, "gone") == {"10", "11", "12"}


def test_a_flood_does_not_fill_the_log(ready: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The oldest entries of a phone go first, but none that is still valid or still runs."""
    _check_the_bound(ready, monkeypatch)


def test_the_bound_holds_while_the_commands_come(ready: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody has to open the log for the clean-up."""
    monkeypatch.setattr(command_log, "ROWS_MAX", 3)
    monkeypatch.setattr(command_log, "_TRIM_EVERY", 5)
    _fill(ready, PHONE, list(range(1, 11)))
    for number in range(5):
        assert _log(ready).begin(PHONE, _command("chats.send", command_id=f"new-{number}"))
    with Session(ready) as session:
        assert len(session.scalars(select(RemoteControlCommandModel)).all()) <= 3 + 5


@pytest.fixture
def postgres() -> Generator[Engine]:
    """Yield an engine on a new schema that holds only the chats, and drop the schema after.

    Yields:
        The engine.
    """
    schema = f"sky1739_test_{os.getpid()}_{time.monotonic_ns()}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    made = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        Base.metadata.create_all(made, tables=_TABLES[:1])
        yield made
    finally:
        made.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _migrate(engine: Engine, step: str) -> None:
    """Run one direction of the migration.

    Args:
        engine: The database.
        step: ``upgrade`` or ``downgrade``.
    """
    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "b9d4f2a8e375_add_local_remote_control.py"
    spec = importlib.util.spec_from_file_location("sky1739_migration", path)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        getattr(module, step)()


@needs_postgres
def test_the_migration_goes_up_and_down(postgres: Engine) -> None:
    """The tables are as in the models, and downgrade removes all of them."""
    _migrate(postgres, "upgrade")
    found = inspect(postgres)
    for table in _TABLES[1:]:
        columns = {column["name"]: column["nullable"] for column in found.get_columns(table.name)}
        assert columns == {column.name: bool(column.nullable) for column in table.columns}
        assert found.get_pk_constraint(table.name)["constrained_columns"] == [key.name for key in table.primary_key]
        assert {index["name"] for index in found.get_indexes(table.name)} == {index.name for index in table.indexes}
    _migrate(postgres, "downgrade")
    assert inspect(postgres).get_table_names() == ["agent_conversations"]
    _migrate(postgres, "upgrade")


@needs_postgres
def test_postgres_bounds_the_log(postgres: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same bound holds with the real database."""
    _migrate(postgres, "upgrade")
    _agree(postgres, policy.set_switch(postgres, USER, "enabled", True))
    _pair(postgres)
    _check_the_bound(postgres, monkeypatch)


@needs_postgres
def test_postgres_runs_one_command_and_makes_one_row_of_limits(postgres: Engine) -> None:
    """The locks and the unique key hold with real connections, and a deleted chat takes its choice along."""
    _migrate(postgres, "upgrade")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _index: policy.set_switch(postgres, USER, "git", False), range(8)))
    with Session(postgres) as session:
        assert session.query(RemoteControlLimitsModel).count() == 1
    _agree(postgres, policy.set_switch(postgres, USER, "enabled", True))
    _pair(postgres)
    assert _run_together(postgres) == [False] * 7 + [True]
    # The phone chooses the chat id, so the longest one must fit into its column.
    longest = _command("chats.send", "c" * 200, command_id="command-2")
    assert earlier_result(_log(postgres), PHONE, longest) is None
    _log(postgres).finish(PHONE, longest.command_id, Result(Code.OK, {"turn_id": "t" * 200}))
    assert earlier_result(_log(postgres), PHONE, longest) == Result(Code.OK, {"turn_id": "t" * 200}, repeated=True)
    for index in range(10):
        _add_chat(postgres, f"twice-{index}")
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _, chat=f"twice-{index}": policy.set_chat(postgres, USER, chat, False), range(8)))
        assert policy.read_limits(postgres, USER).chats[f"twice-{index}"] is False
    _add_chat(postgres, "in")
    policy.set_chat(postgres, USER, "in", False)
    with Session(postgres) as session, session.begin():
        session.delete(session.get_one(AgentConversationModel, "in"))
    assert "in" not in policy.read_limits(postgres, USER).chats


@pytest.mark.skipif(sys.platform == "win32", reason="a pipe with a name needs Unix")
def test_a_pipe_does_not_block_the_read(tmp_path: Path) -> None:
    """Only a regular file opens."""
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(PrivateFileError):
        open_shown(tmp_path, "pipe")
