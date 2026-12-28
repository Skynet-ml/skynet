"""Tests for the message list of phone control, with the phone side of the vector generator."""

from __future__ import annotations

import importlib.util
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from core.local.chat_providers.base import ApprovalDecision, ChatMode
from core.remote_control import pairing, protocol
from core.remote_control.pairing import RemoteControlError
from core.remote_control.protocol import (
    COMMANDS,
    Code,
    Command,
    CommandRefusedError,
    ExpiredCommand,
    LogEntry,
    Result,
    approval_hash,
    approval_to_show,
    check_approval,
    earlier_result,
)

from .test_pairing import CONTRACT, refused

_SPEC = importlib.util.spec_from_file_location(
    "remote_control_protocol_vectors", CONTRACT / "generate_protocol_vectors.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
phone: Any = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(phone)

VECTORS = json.loads((CONTRACT / "vectors" / "protocol.json").read_text(encoding="utf-8"))
SWIFT = json.loads((CONTRACT / "vectors" / "protocol-swift.json").read_text(encoding="utf-8"))
NOW = phone.NOW
APPROVAL = phone.APPROVAL

# The table of the issue, written by hand. The device key also signs what only stops work of the phone or reads it again.
DEVICE_KEY_COMMANDS = {
    "chats.list",
    "chats.open",
    "chats.follow",
    "chats.follow_list",
    "limits.read",
    "new_chat.capabilities",
    "route.addresses",
    "chats.stop",
    "chats.deny",
    "command.status",
    "terminal.input",
    "terminal.resize",
    "attachments.cancel",
    "controls.read",
    "tasks.stop",
    "terminal.end",
    "terminal.follow",
}
ALL_COMMANDS = {
    "chats.list",
    "chats.open",
    "chats.follow",
    "chats.follow_list",
    "command.status",
    "chats.send",
    "chats.queue",
    "chats.edit_queued",
    "chats.send_queued",
    "chats.resume_queue",
    "chats.steer",
    "chats.take_back",
    "chats.stop",
    "chats.approve",
    "chats.deny",
    "chats.answer",
    "chats.compact",
    "limits.read",
    "new_chat.capabilities",
    "new_chat.start",
    "controls.read",
    "controls.model",
    "controls.effort",
    "controls.fast",
    "controls.permission_mode",
    "controls.plan_mode",
    "controls.answer_plan",
    "controls.approve_session",
    "changes.list",
    "changes.diff",
    "tasks.list",
    "tasks.stop",
    "attachments.begin",
    "attachments.part",
    "attachments.end",
    "attachments.cancel",
    "terminal.list",
    "terminal.open",
    "terminal.follow",
    "terminal.input",
    "terminal.resize",
    "terminal.end",
    "files.list",
    "files.search",
    "files.read",
    "git.status",
    "git.diff",
    "git.branches",
    "git.make_branch",
    "git.switch",
    "git.commit",
    "git.pull",
    "git.push",
    "git.open_pull_request",
    "git.read_pull_request",
    "route.addresses",
}


class MemoryLog:
    """A command log that a test can restart."""

    def __init__(self) -> None:
        """Start with no command."""
        self.rows: dict[tuple[str, str], tuple[str, str, Result | None]] = {}

    def begin(self, phone_id: str, command: Command) -> bool:
        """Store a new id.

        Args:
            phone_id: The phone.
            command: The command.

        Returns:
            ``False`` for a known id.
        """
        row = (phone_id, command.command_id)
        if row in self.rows:
            return False
        self.rows[row] = (command.content_hash, "running", None)
        return True

    def finish(self, phone_id: str, command_id: str, result: Result) -> None:
        """Store the result.

        Args:
            phone_id: The phone.
            command_id: The command.
            result: The result.
        """
        row = (phone_id, command_id)
        self.rows[row] = (self.rows[row][0], "done", result)

    def lookup(self, phone_id: str, command_id: str, content_hash: str = "") -> LogEntry | None:
        """Return a row.

        Args:
            phone_id: The phone.
            command_id: The command.
            content_hash: The hash of the command that has the id now.

        Returns:
            The entry, or ``None`` for an unknown id.
        """
        if (phone_id, command_id) not in self.rows:
            return None
        stored, state, result = self.rows[phone_id, command_id]
        return LogEntry(stored == content_hash, state, result)

    def restart(self) -> None:
        """Forget which commands run now, as a new process does."""
        for row, (content_hash, state, _) in self.rows.items():
            if state == "running":
                self.rows[row] = (content_hash, "unknown", None)


def read(command_type: str, data: bytes, now: int = NOW) -> Command:
    """Read one command in a new session.

    Args:
        command_type: The type in the encrypted header.
        data: The plaintext.
        now: The time of the computer.

    Returns:
        The command.
    """
    command = phone.channel(now=now).read_plain(command_type, data)
    assert isinstance(command, Command)
    return command


def read_late(command_type: str, data: bytes) -> ExpiredCommand:
    """Read a command after its 60 seconds.

    Args:
        command_type: The type in the encrypted header.
        data: The plaintext.

    Returns:
        What the caller gets.
    """
    command = phone.channel(now=NOW + 3_600_000).read_plain(command_type, data)
    assert isinstance(command, ExpiredCommand)
    return command


def read_refused(code: str, command_type: str, data: bytes, now: int = NOW) -> CommandRefusedError:
    """Check that a command is refused with one code.

    Args:
        code: The expected code.
        command_type: The type in the encrypted header.
        data: The plaintext.
        now: The time of the computer.

    Returns:
        The error.
    """
    with pytest.raises(CommandRefusedError) as caught:
        read(command_type, data, now)
    assert caught.value.code == code
    return caught.value


def test_files_are_what_the_generator_makes() -> None:
    """The committed files are the output of the committed generator."""
    assert phone.render(phone.build()) == phone.VECTORS.read_text(encoding="utf-8")
    assert phone.render(phone.build_schema()) == phone.SCHEMA.read_text(encoding="utf-8")


def test_the_table_is_the_table_of_the_issue() -> None:
    """Each command is there with its key, and has one valid and one invalid vector."""
    assert set(COMMANDS) == ALL_COMMANDS
    assert {name for name, spec in COMMANDS.items() if spec.key == protocol.DEVICE_KEY} == DEVICE_KEY_COMMANDS
    assert {spec.group for spec in COMMANDS.values()} == {*protocol.GROUPS, ""}
    assert [name for name, spec in COMMANDS.items() if not spec.group] == [protocol.STATUS]
    assert COMMANDS["limits.read"].group == "chats"
    vectors = {case["type"]: case for case in VECTORS["commands"]}
    assert set(vectors) == ALL_COMMANDS
    assert all(case["plaintext"] and len(case["invalid"]) >= 2 for case in vectors.values())


def test_work_and_consent_lists() -> None:
    """The mode limit and the consent check get their lists from the table."""
    consent = {name for name, spec in COMMANDS.items() if spec.consent}
    assert consent == {
        "new_chat.start",
        "chats.send",
        "chats.steer",
        "chats.answer",
        "chats.compact",
        "controls.answer_plan",
        "chats.queue",
        "chats.edit_queued",
        "chats.send_queued",
        "chats.resume_queue",
    }
    work = {name for name, spec in COMMANDS.items() if spec.work}
    # An edit is work too: the message can come from the computer, with a mode above the limit of the phone.
    assert work == consent | {"chats.approve", "controls.approve_session"}


def test_parts_have_their_own_rate() -> None:
    """A picture in many parts and quick typing do not use the rate of the commands."""
    parts = {name for name, spec in COMMANDS.items() if spec.rate == protocol.RATE_PARTS}
    assert parts == {"attachments.part", "files.read", "terminal.input"}


def test_words_of_the_app_are_the_words_of_the_contract() -> None:
    """A new permission mode or approval answer needs a change of the contract."""
    assert protocol.MODE["enum"] == [str(mode) for mode in ChatMode]
    assert protocol.CHOICE["enum"] == [str(choice) for choice in ApprovalDecision]


def test_every_code_of_the_two_other_modules_is_in_the_list() -> None:
    """One list has every code that this package can raise."""
    folder = Path(protocol.__file__).parent
    source = "".join((folder / name).read_text(encoding="utf-8") for name in ("pairing.py", "session.py"))
    raised = set(re.findall(r'RemoteControlError\("([a-z_]+)"', source))
    raised |= set(re.findall(r'(?:_end|_request_refusal =)\(? ?"([a-z_]+)"', source))
    assert len(raised) > 20
    assert raised <= {str(code) for code in Code}


def test_no_label_starts_with_another_one() -> None:
    """Bytes for one purpose are never bytes for another one."""
    package = Path(protocol.__file__).parent
    paths = [*package.glob("*.py"), package.parent / "local" / "remote" / "local_listener.py"]
    source = "".join(path.read_text(encoding="utf-8") for path in paths)
    labels = sorted(set(re.findall(r'"skynet-remote/([^"]+)"', source)))
    # The 19 labels between a phone and the computer, and the two of the computer key at the server.
    assert len(labels) == 21
    assert not any(b.startswith(a) for a in labels for b in labels if a != b)


def walk(schema: Mapping[str, Any], name: str = "") -> Iterator[tuple[str, Mapping[str, Any]]]:
    """List every field of a schema.

    Args:
        schema: The schema.
        name: The name of the field that has it.

    Yields:
        The name and schema of each field.
    """
    if name:
        yield name, schema
    for field, inner in schema.get("properties", {}).items():
        yield from walk(inner, field)
    if "items" in schema:
        yield from walk(schema["items"], name)


SECRET_NAME = re.compile(r"key|pass|secret|token|credential|sign_?in|login|sandbox|path|folder$|url|env", re.IGNORECASE)


def test_no_command_has_a_field_for_a_secret_or_a_raw_path() -> None:
    """A field with such a name must have the strict type that is written here."""
    allowed = {"path": protocol.PROJECT_PATH, "remote_key": protocol.OPAQUE_ID}
    # This command opens no file: the path only finds the chat's own record of the edits.
    looked_up = {("changes.diff", "path"): protocol.CHANGED_PATH}
    found = set()
    for command, spec in COMMANDS.items():
        for name, schema in walk(spec.body):
            if SECRET_NAME.search(name):
                assert schema == looked_up.get((command, name), allowed.get(name)), name
                found.add(name)
            if re.search(r"folder|account|key|repository_id", name) and name != "repository":
                assert schema == protocol.OPAQUE_ID, name
    assert found == set(allowed)


@pytest.mark.parametrize(
    "path", ["aux.c", "src/con.py", "~x", "src/a:b.txt", "end.", "back\\slash", "..a/b..", "שלום.md"]
)
def test_a_changed_file_can_have_each_name(path: str) -> None:
    """The phone can ask for the diff of each file that the list has."""
    protocol._check(path, protocol.CHANGED_PATH)


@pytest.mark.parametrize(
    "path", ["", "/etc/passwd", ".", "..", "../x", "a/../../x", "a/./b", "a/..", "nul\0x", "x" * 4097]
)
def test_a_changed_file_is_in_the_folder(path: str) -> None:
    """A path that starts at the root or leaves the folder is refused before the handler."""
    refused("malformed", protocol._check, path, protocol.CHANGED_PATH)


def test_every_free_text_of_a_command_is_for_people_or_models() -> None:
    """Every other text of a command has a strict form, whatever its name is."""
    free = {
        (command, name)
        for command, spec in COMMANDS.items()
        for name, schema in walk(spec.body)
        if schema["type"] == "string" and not schema.keys() & {"pattern", "enum"}
    }
    assert free == {
        ("chats.send", "text"),
        ("chats.queue", "text"),
        ("chats.edit_queued", "text"),
        ("chats.steer", "text"),
        ("chats.answer", "question_id"),  # the text of the question for one CLI
        ("chats.answer", "values"),
        ("new_chat.start", "text"),
        ("controls.answer_plan", "text"),
        ("terminal.input", "data"),
        ("files.search", "query"),
        ("git.commit", "message"),
        ("git.open_pull_request", "title"),
        ("git.open_pull_request", "body"),
    }


def test_no_answer_has_a_secret() -> None:
    """A new field with such a name in a result or event needs a decision here."""
    schemas = [spec.result for spec in COMMANDS.values()]
    schemas += [protocol.FAILURE, protocol.READY, protocol.SIGNAL, *protocol.EVENTS.values()]
    found = {name for schema in schemas for name, _ in walk(schema) if SECRET_NAME.search(name)}
    assert found == {
        "path",  # of a file inside the project
        "old_path",
        "folder_path",  # from the approved folder to the folder of a chat, or to its repository
        "paths",
        "url",  # of a pull request
        "remote_key",
        "key_id",
        "saved_keys",
        "sandbox",  # on, off or unknown
    }


def test_no_remote_address_has_a_user_part() -> None:
    """That part can be a token: a clone with one keeps it in the address."""
    for user in ("x-access-token:t0ken@", "t0ken@", "git@"):
        for scheme in ("https", "ssh"):
            # Git also uses the user part after three slashes.
            for slashes in ("//", "///"):
                address = f"{scheme}:{slashes}{user}github.com/o/r.git"
                refused("malformed", protocol._check, address, protocol.REMOTE_ADDRESS)
    for address in ("https://github.com/o/r.git", "git@github.com:o/r.git", "ssh://github.com/o/r", "/srv/git/r"):
        protocol._check(address, protocol.REMOTE_ADDRESS)


def test_the_published_patterns_mean_the_same_in_other_languages() -> None:
    """Other readers of the schema use ``re.search`` or JavaScript with the flag ``u``.

    JavaScript refuses each other escape. Its ``.`` stops at more characters
    than in Python, and Python's ``$`` also matches before a last line feed.
    """
    schemas = [part for spec in COMMANDS.values() for part in (spec.body, spec.result)]
    patterns = {inner["pattern"] for schema in schemas for _, inner in walk(schema) if "pattern" in inner}
    assert protocol.FILE_NAME["pattern"] in patterns
    for pattern in patterns:
        rest = re.sub(r"\\(?:x[0-9a-f]{2}|u[0-9a-f]{4}|[n$()*+./?\[\\\]^{|}])", "", pattern)
        assert "\\" not in rest
        assert "." not in re.sub(r"\[[^\]]*\]", "", rest)
        example = phone.EXAMPLES.get(pattern)
        assert example is None or (re.search(pattern, example) and not re.search(pattern, example + "\n"))


def test_every_object_refuses_unknown_fields() -> None:
    """No schema of the contract is open."""
    schemas = [part for spec in COMMANDS.values() for part in (spec.body, spec.result)]
    for schema in (*schemas, *protocol.EVENTS.values(), protocol.READY, protocol.FAILURE, protocol.SIGNAL):
        for _, inner in walk(schema, "top"):
            assert inner["type"] != "object" or inner["additionalProperties"] is False


@pytest.mark.parametrize("case", VECTORS["commands"], ids=lambda case: case["type"])
def test_command_vectors(case: dict[str, Any]) -> None:
    """The valid message is read, and each invalid one is refused.

    Args:
        case: The vectors of one command.
    """
    command = read(case["type"], case["plaintext"].encode())
    assert command.body == json.loads(case["body"])
    assert command.spec == COMMANDS[case["type"]]
    jsonschema.Draft202012Validator(command.spec.body).validate(command.body)
    jsonschema.Draft202012Validator(command.spec.result).validate(json.loads(case["result"]))
    for invalid in case["invalid"]:
        error = read_refused(invalid["error"], case["type"], invalid["plaintext"].encode())
        assert (error.command_id, error.command_type) == (command.command_id, case["type"])


@pytest.mark.parametrize("case", VECTORS["invalid"], ids=lambda case: case["name"])
def test_invalid_commands(case: dict[str, str]) -> None:
    """Each broken rule gives its own code.

    Args:
        case: One invalid vector.
    """
    read_refused(case["error"], case["type"], case["plaintext"].encode())


def test_text_that_is_no_command_gets_no_answer() -> None:
    """Without a head there is no command id, so the error is not a refused command."""
    for data in (b"", b"{}\n{}", b"\xff\n{}", phone.command("chats.list").replace(b'"kind"', b'"kin"')):
        with pytest.raises(RemoteControlError) as caught:
            read("chats.list", data)
        assert not isinstance(caught.value, CommandRefusedError)
        assert caught.value.code == "malformed"
    read_refused("malformed", "chats.steer", phone.command("chats.steer", b'{"text":"\xff"}'))


def test_real_repository_paths_and_branches_are_accepted() -> None:
    """The strict forms do not refuse normal names."""
    for path in ("a", ".github/workflows/ci.yml", "a..b/c...d", "src/[id]/page.tsx", "תיקייה/קובץ.txt", ".env"):
        read("files.read", phone.command("files.read", {"folder_id": "f", "path": path}))
    for branch in ("main", "feat/sky-1", "release-1.2", "ענף", "a.b@c"):
        body = {**phone.sample(COMMANDS["git.switch"].body), "name": branch}
        read("git.switch", phone.command("git.switch", body))


def test_counter_only_goes_up() -> None:
    """An old counter is refused, also with a new session message around it."""
    computer_session, phone_session = phone.sessions()
    channel = phone.channel(computer_session)

    def send(counter: int) -> Command:
        """Send one command.

        Args:
            counter: Its counter.

        Returns:
            What the computer read.
        """
        data = phone.command("chats.list", counter=counter, command_id=bytes([counter]) * 16)
        return channel.read(phone_session.seal("chats.list", data))

    send(1)
    send(3)
    for old in (3, 2, 1):
        refused("replayed", send, old)
    send(4)
    text = phone_session.seal("chats.list", phone.command("chats.list", counter=5))
    channel.read(text)
    # A route can bring the same text two times. It is no error and gets no answer.
    assert channel.read(text) is None


def test_a_command_with_a_wrong_signature_does_not_use_its_counter() -> None:
    """Only a correct signature moves the counter."""
    channel = phone.channel()
    with pytest.raises(CommandRefusedError):
        channel.read_plain("chats.list", phone.command("chats.list", counter=9, key=phone.base.OTHER_KEY))
    channel.read_plain("chats.list", phone.command("chats.list", counter=1))


def test_command_ends_after_60_seconds() -> None:
    """The clock of the computer decides."""
    data = phone.command("chats.stop")
    assert read("chats.stop", data, NOW + 59_999).expires_at == NOW + 60_000
    late = phone.channel(now=NOW + 60_000).read_plain("chats.stop", data)
    assert earlier_result(MemoryLog(), "phone", late) == Result(Code.EXPIRED)
    read_refused("bad_expiry", "chats.stop", data, NOW - 5_001)


def test_phone_with_a_wrong_clock_can_send() -> None:
    """The phone takes the time from ``ready``. Its own date is in no message."""
    computer_session, phone_session = phone.sessions()
    channel = phone.channel(computer_session)
    received = phone.PhoneChannel(phone_session).receive(channel.ready(phone.sample(protocol.LIMITS), "1.0.0")[0])
    assert received is not None
    kind, _, body = received
    assert (kind, body["time"]) == ("remote.ready", NOW)
    data = phone.command("chats.list", expires_at=body["time"] + 60_000)
    channel.read(phone_session.seal("chats.list", data))


def test_repeated_command_gives_the_first_result() -> None:
    """A repeat in a new session and after a restart does no work."""
    log, runs = MemoryLog(), []

    def handle(data: bytes) -> Result:
        """Read a command in a new session and do its work one time.

        Args:
            data: The plaintext.

        Returns:
            The result.
        """
        command = read("chats.send", data)
        early = earlier_result(log, phone.PHONE.phone_id, command)
        if early is not None:
            return early
        runs.append(command.command_id)
        result = Result(Code.OK, {"turn_id": f"turn-{len(runs)}"})
        log.finish(phone.PHONE.phone_id, command.command_id, result)
        return result

    body = {"client_turn_id": "t", "text": "x"}
    first = handle(phone.command("chats.send", body))
    again = handle(phone.command("chats.send", body, counter=7, expires_at=NOW + 30_000))
    assert (first.repeated, again.repeated) == (False, True)
    assert again.body == first.body
    changed = handle(phone.command("chats.send", {**body, "text": "y"}))
    assert (changed.code, changed.body) == (Code.COMMAND_CHANGED, {})
    other_chat = handle(phone.command("chats.send", body, ids={"chat": "chat-2"}))
    assert other_chat.code == Code.COMMAND_CHANGED
    assert len(runs) == 1


def test_command_with_no_result_does_not_run_again() -> None:
    """A repeat while it runs, or after a crash, says so."""
    log = MemoryLog()
    command = read("chats.compact", phone.command("chats.compact"))
    assert earlier_result(log, "phone", command) is None
    assert earlier_result(log, "phone", command) == Result(Code.IN_PROGRESS)
    log.restart()
    assert earlier_result(log, "phone", command) == Result(Code.RESULT_UNKNOWN)
    assert earlier_result(log, "other phone", command) is None


def test_known_command_is_answered_after_its_time() -> None:
    """The log comes before the 60 seconds, so a lost answer does not look like "not sent"."""
    log = MemoryLog()
    body = {"client_turn_id": "t", "text": "x"}
    data = phone.command("chats.send", body)
    command = read("chats.send", data)
    assert earlier_result(log, "phone", command) is None
    late = read_late("chats.send", data)
    assert earlier_result(log, "phone", late) == Result(Code.IN_PROGRESS)
    log.finish("phone", command.command_id, Result(Code.OK, {"turn_id": "turn-1"}))
    assert earlier_result(log, "phone", late) == Result(Code.OK, {"turn_id": "turn-1"}, repeated=True)
    changed = read_late("chats.send", phone.command("chats.send", {**body, "text": "y"}))
    assert earlier_result(log, "phone", changed) == Result(Code.COMMAND_CHANGED)


def test_unknown_late_command_is_refused_and_cannot_run() -> None:
    """It is not in the log after it, and its form has nothing to work with."""
    log = MemoryLog()
    late = read_late("chats.compact", phone.command("chats.compact"))
    for _ in range(2):
        assert earlier_result(log, "phone", late) == Result(Code.EXPIRED)
    assert log.rows == {}
    assert set(vars(late)) == {"type", "command_id", "content_hash"}
    # The signature, the counter and the form are still checked before the time.
    channel = phone.channel(now=NOW + 3_600_000)
    for code, bad in (
        ("bad_signature", phone.command("chats.compact", key=phone.base.OTHER_KEY)),
        ("malformed", phone.command("chats.compact", {"x": 1})),
        ("replayed", phone.command("chats.compact", counter=1)),
    ):
        with pytest.raises(CommandRefusedError) as caught:
            channel.read_plain("chats.compact", bad)
        assert caught.value.code == code


def ask_status(log: MemoryLog, command_id: str, phone_id: str = "phone") -> Mapping[str, Any]:
    """Ask for the state of a command as the phone does.

    Args:
        log: The store.
        command_id: The command.
        phone_id: The phone that asks.

    Returns:
        The body of the result, which the contract allows.
    """
    command = read(protocol.STATUS, phone.command(protocol.STATUS, {"command_id": command_id}))
    before = dict(log.rows)
    result = earlier_result(log, phone_id, command)
    assert result is not None
    assert result.code == Code.OK
    assert log.rows == before
    assert phone.channel().result(command.command_id, command.type, result)
    return result.body


def test_status_tells_what_became_of_a_command() -> None:
    """Each state has its own answer, and the question itself is not in the log."""
    log = MemoryLog()
    command = read("chats.queue", phone.command("chats.queue"))
    assert ask_status(log, command.command_id) == {"state": "not_known"}
    assert earlier_result(log, "phone", command) is None
    assert ask_status(log, command.command_id) == {"state": "running"}
    log.restart()
    assert ask_status(log, command.command_id) == {"state": "done", "code": "result_unknown", "ids": {}}
    log.finish("phone", command.command_id, Result(Code.OK, {"queued_message_id": "q-1"}))
    done = {"state": "done", "code": "ok", "ids": {"queued_message_id": "q-1"}}
    assert ask_status(log, command.command_id) == done
    log.finish("phone", command.command_id, Result(Code.FAILED, {}, "hook_timeout", "A hook did not end."))
    failure = {"state": "done", "code": "failed", "reason": "hook_timeout", "message": "A hook did not end.", "ids": {}}
    assert ask_status(log, command.command_id) == failure
    for reason in ("turn_running", "other_turn", "already_started"):
        log.finish("phone", command.command_id, Result(Code.FAILED, {}, reason))
        nothing = {"state": "refused", "code": "failed", "reason": reason, "ids": {}}
        assert ask_status(log, command.command_id) == nothing
    log.finish("phone", command.command_id, Result(Code.NOT_ALLOWED, {}, "mode"))
    refusal = {"state": "refused", "code": "not_allowed", "reason": "mode", "ids": {}}
    assert ask_status(log, command.command_id) == refusal


def test_status_has_no_text_and_nothing_of_another_phone() -> None:
    """Only ids leave the log, and only for the phone that sent the command."""
    log = MemoryLog()
    command = read("chats.take_back", phone.command("chats.take_back"))
    assert earlier_result(log, "phone", command) is None
    log.finish("phone", command.command_id, Result(Code.OK, {"text": "hidden words"}))
    assert ask_status(log, command.command_id) == {"state": "done", "code": "ok", "ids": {}}
    assert ask_status(log, command.command_id, "other phone") == {"state": "not_known"}


def test_result_ids_are_the_ids_of_the_table() -> None:
    """The state of a command can name each thing that a command makes."""
    ids = {name for spec in COMMANDS.values() for name in spec.result["properties"] if name.endswith("_id")}
    # These are parts of a state that a phone reads. No command makes them.
    assert ids - {"folder_id", "log_id", "last_event_id", "account_id"} == set(protocol.RESULT_IDS)


def approve(approval: Mapping[str, Any], command_type: str = "chats.approve", **ids: str) -> Command:
    """Approve what the phone shows.

    Args:
        approval: The request on the screen.
        command_type: The command.
        **ids: A changed chat, turn or call.

    Returns:
        The command as the computer reads it.
    """
    data = phone.command(command_type, {"request_hash": approval_hash(approval)}, ids={**phone.IDS, **ids})
    return read(command_type, data)


def test_approval_names_one_request() -> None:
    """The same command in another chat, turn, call or folder is not approved."""
    check_approval(approve(APPROVAL), APPROVAL, "chat-1")
    check_approval(approve(APPROVAL, "controls.approve_session"), APPROVAL, "chat-1")
    for ids in ({"chat": "chat-2"}, {"turn": "turn-2"}, {"call": "call-2"}):
        refused("request_changed", check_approval, approve(APPROVAL, **ids), APPROVAL, "chat-1")
    refused("not_waiting", check_approval, approve(APPROVAL), None, "chat-1")
    once = {**APPROVAL, "choices": ["accept", "decline"]}
    check_approval(approve(once), once, "chat-1")
    refused("request_changed", check_approval, approve(once, "controls.approve_session"), once, "chat-1")


def test_approval_hash_covers_everything_that_the_person_reads() -> None:
    """Each changed field gives another hash, and no field is left out."""
    vector = VECTORS["approval"]
    assert vector["hash"] == approval_hash(APPROVAL)
    # The computer works out ``session_reach`` again when it applies the answer, so the hash does not bind it.
    not_in_the_hash = {"turn_id", "call_id", "complete", "session_reach"}
    assert approval_hash({name: value for name, value in APPROVAL.items() if name != "subagent"}) != vector["hash"]
    assert {case["field"] for case in vector["changed"]} == set(protocol.APPROVAL["properties"]) - not_in_the_hash
    assert len({case["hash"] for case in vector["changed"]} | {vector["hash"]}) == 1 + len(vector["changed"])
    for case in vector["changed"]:
        waiting = {**APPROVAL, case["field"]: case["value"]}
        assert approval_hash(waiting) == case["hash"]
        refused("request_changed", check_approval, approve(APPROVAL), waiting, "chat-1")
    joined = {**APPROVAL, "title": "Run a commandrm", "detail": " -r build"}
    assert approval_hash(joined) != approval_hash(APPROVAL)


def test_request_that_is_too_large_cannot_be_approved() -> None:
    """The phone gets a cut text that says so, and the computer refuses an approval."""
    room = VECTORS["approval"]["largest_repeats"]
    largest = {**APPROVAL, "arguments": "\U0001f4f1" * room}
    assert approval_to_show(largest) == largest
    check_approval(approve(largest), largest, "chat-1")
    larger = {**APPROVAL, "arguments": "\U0001f4f1" * (room + 1)}
    shown = approval_to_show(larger)
    assert shown["complete"] is False
    protocol._check(shown, protocol.APPROVAL)
    for text in (larger, shown):
        refused("too_large_to_show", check_approval, approve(text), larger, "chat-1")


@pytest.mark.parametrize("case", VECTORS["from_computer"], ids=lambda case: case["name"])
def test_messages_from_the_computer(case: dict[str, Any]) -> None:
    """A changed, missing or reordered batch is refused, a repeated one is dropped, and parts join in order.

    Args:
        case: Texts in one session, and what the phone says to each one.
    """
    receiver = phone.PhoneChannel(phone.sessions()[1])
    said = []
    for text in case["texts"]:
        try:
            received = receiver.receive(text)
            said.append(received[0] if received else "")
        except RemoteControlError as error:
            said.append(error.code)
    assert said == case["expected"]


def test_computer_refuses_to_send_what_the_contract_does_not_allow() -> None:
    """A handler cannot send an unknown event, field or result by mistake."""
    channel = phone.channel()
    refused("malformed", channel.events, [{"type": "chat.secret"}])
    refused("malformed", channel.events, [{"type": "list.removed", "event_id": "e", "chat_id": "c", "text": "x"}])
    refused("malformed", channel.result, "id", "chats.stop", Result(Code.OK, {"text": "x"}))
    refused("malformed", channel.result, "id", "chats.take_back", Result(Code.OK))
    refused("malformed", channel.result, "id", "chats.stop", Result(Code.FAILED, {"text": "x"}))
    assert channel.result("id", "chats.take_back", Result(Code.OK, repeated=True))
    assert channel.result("id", "chats.delete", Result(Code.UNKNOWN_COMMAND))
    assert channel.events([{"type": "list.removed", "event_id": "e", "chat_id": "c"}])


def test_reason_is_a_short_code() -> None:
    """The output of a program cannot get to the phone as a reason."""
    channel = phone.channel()
    for reason in ("fatal: no such remote", "Rejected", "a\n"):
        refused("malformed", channel.result, "id", "git.push", Result(Code.FAILED, reason=reason))
    for reasons in protocol.REASONS.values():
        assert len(set(reasons)) == len(reasons)
        for reason in reasons:
            assert channel.result("id", "git.push", Result(Code.FAILED, reason=reason))
    assert set(protocol.REASONS["git"]) >= {
        "rejected",
        "hook_failed",
        "hook_timeout",
        "host_unreachable",
        "hooks_changed",
        "detached",
        "pull_request_exists",
    }


def test_a_new_optional_field_needs_a_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    """The computer lists what it reads, and refuses a field that it does not know.

    Args:
        monkeypatch: The pytest patcher.
    """
    limits = phone.sample(protocol.LIMITS)

    def listed() -> list[str]:
        """Read the features from the first message.

        Returns:
            The names.
        """
        computer_session, phone_session = phone.sessions()
        received = phone.PhoneChannel(phone_session).receive(phone.channel(computer_session).ready(limits, "1")[0])
        assert received is not None
        return received[2]["features"]

    assert protocol.FEATURES == ()
    assert listed() == []
    newer = phone.command("chats.compact", {"focus": "tests"})
    read_refused("malformed", "chats.compact", newer)
    monkeypatch.setattr(protocol, "FEATURES", ("compact_focus",))
    schema = protocol._object({}, {"focus": protocol.WORD})
    monkeypatch.setitem(COMMANDS, "chats.compact", replace(COMMANDS["chats.compact"], body=schema))
    assert listed() == ["compact_focus"]
    assert read("chats.compact", newer).body == {"focus": "tests"}


def test_replay_has_a_limit() -> None:
    """A phone that missed too much gets a snapshot."""
    event = {"type": "chat.event", "chat_id": "c", "event_id": "e", "data": "{}"}
    assert protocol.can_replay([])
    assert protocol.can_replay([event] * 500)
    assert not protocol.can_replay([event] * 501)
    empty = len(json.dumps({**event, "data": ""}, separators=(",", ":")))
    # Each of these characters has 2 bytes.
    data = "ש" * ((512 * 1024 - empty) // 2)
    assert protocol.can_replay([{**event, "data": data}])
    assert not protocol.can_replay([{**event, "data": data + "שש"}])


def test_gap_is_repaired_with_no_loss_and_no_double() -> None:
    """The phone opens a new session and follows from the last good event id."""
    events = [
        {"type": "chat.event", "chat_id": "chat-1", "event_id": f"log:{number}", "data": "{}"} for number in range(6)
    ]
    applied: list[str] = []

    def take(receiver: Any, texts: list[str]) -> None:
        """Give texts to the phone, which applies each new batch.

        Args:
            receiver: The channel of the phone.
            texts: The texts that the route brings.
        """
        for text in texts:
            received = receiver.receive(text)
            if received is not None:
                applied.extend(event["event_id"] for event in received[2]["events"])

    computer_session, phone_session = phone.sessions()
    computer, receiver = phone.channel(computer_session), phone.PhoneChannel(phone_session)
    batches = [computer.events([event]) for event in events]
    take(receiver, [*batches[0], *batches[1], *batches[1], *batches[0]])
    refused("events_missing", take, receiver, batches[3])
    refused("events_missing", take, receiver, batches[2])

    computer_session, phone_session = phone.sessions()
    last = next(number for number, event in enumerate(events) if event["event_id"] == applied[-1])
    missed = events[last + 1 :]
    assert protocol.can_replay(missed)
    take(phone.PhoneChannel(phone_session), phone.channel(computer_session).events(missed))
    assert applied == [event["event_id"] for event in events]


def test_restart_leaves_no_open_state() -> None:
    """The contract has an ended state for a turn and a task, and no way to say that a lost turn runs."""
    ended = protocol.SNAPSHOT["properties"]["ended"]
    protocol._check({"turn_id": "t", "state": "lost", "reason": "app_restarted"}, ended)
    refused("malformed", protocol._check, {"turn_id": "t", "state": "running", "reason": "app_restarted"}, ended)
    task = COMMANDS["tasks.list"].result["properties"]["tasks"]["items"]["properties"]["state"]
    assert "lost" in task["enum"]


def test_queue_is_always_complete_and_says_if_it_waits() -> None:
    """The snapshot and the event have the same form, with the settings of each message."""
    assert protocol.EVENTS["chat.queue"]["properties"]["queue"] == protocol.SNAPSHOT["properties"]["queue"]
    message = protocol.QUEUE["properties"]["messages"]["items"]
    assert {"permission_mode", "plan_mode", "queued_at", "media_names"} <= set(message["required"])
    assert {"model", "from_device", "problem"} == set(message["properties"]) - set(message["required"])
    channel = phone.channel()
    assert channel.result("id", "chats.queue", Result(Code.OK, {"queued_message_id": "q"}))
    assert channel.result("id", "chats.queue", Result(Code.OK, {"turn_id": "t"}))
    refused("malformed", channel.result, "id", "chats.queue", Result(Code.OK))
    both = {"queued_message_id": "q", "turn_id": "t"}
    refused("malformed", channel.result, "id", "chats.queue", Result(Code.OK, both))
    refused("malformed", channel.result, "id", "chats.send", Result(Code.OK, {"queued_message_id": "q"}))


def test_stop_and_steer_name_their_turn() -> None:
    """A late stop cannot end the next turn, and "stopping" is not "stopped"."""
    for name in ("chats.stop", "chats.steer"):
        assert COMMANDS[name].ids == ("chat", "turn")
        read_refused("malformed", name, phone.command(name, ids={"chat": "chat-1"}))
    assert COMMANDS["chats.stop"].result["properties"]["state"]["enum"] == ["stopped", "stopping"]
    assert COMMANDS["chats.send_queued"].optional_ids == ("turn",)


def test_terminal_input_names_its_shell() -> None:
    """Keys for an old shell do not go to a new one."""
    read_refused("malformed", "terminal.input", phone.command("terminal.input", {"terminal_id": "t", "data": "x"}))
    for schema in (protocol.TERMINAL_STATE, protocol.EVENTS["terminal.output"], COMMANDS["terminal.open"].result):
        assert "shell_id" in schema["required"]


def test_push_signal_has_no_content() -> None:
    """The server learns only the type, the ids of the chat and the event, and the phones to skip."""
    signal = protocol.push_signal("needs_you", "chat-1", "event-1")
    assert signal == {"type": "needs_you", "chat_id": "chat-1", "event_id": "event-1"}
    assert protocol.push_signal("answered", "chat-1", "event-1", ["phone-1"])["skip_phone_ids"] == ["phone-1"]
    refused("malformed", protocol.push_signal, "text of the chat", "chat-1", "event-1")
    refused("malformed", protocol.push_signal, "done", "My secret chat", "event-1")


def test_snapshot_of_50_long_messages_goes_in_parts() -> None:
    """A snapshot above 256 KB arrives complete."""
    data = json.dumps({"role": "assistant", "content": "שלום " * 4_000}, ensure_ascii=False)
    messages = [{"message_id": f"m-{number}", "data": data} for number in range(50)]
    snapshot = {**phone.sample(protocol.SNAPSHOT), "messages": messages}
    computer_session, phone_session = phone.sessions()
    texts = phone.channel(computer_session).result("id", "chats.open", Result(Code.OK, snapshot))
    assert len(texts) == 10
    receiver = phone.PhoneChannel(phone_session)
    received = [receiver.receive(text) for text in texts]
    assert received[:-1] == [None] * 9
    assert received[-1] is not None
    assert received[-1][2] == snapshot
    over = {
        **snapshot,
        "messages": [{"message_id": "m", "data": "x" * (protocol.MAX_PARTS * protocol.MAX_PLAINTEXT_BYTES)}],
    }
    # The phone always gets an answer.
    computer_session, phone_session = phone.sessions()
    (text,) = phone.channel(computer_session).result("id", "chats.open", Result(Code.OK, over))
    answer = phone.PhoneChannel(phone_session).receive(text)
    assert answer is not None
    assert (answer[1]["command_id"], answer[1]["code"], answer[2]) == ("id", "too_large", {})
    long = "x" * (protocol.MAX_PARTS * protocol.MAX_PLAINTEXT_BYTES)
    assert len(phone.channel().result("id", "git.push", Result(Code.FAILED, {}, "other", long))) == 1


def test_the_largest_messages_fit_through_the_relay() -> None:
    """The limit holds for the encrypted text, with the longest header that a session can have."""
    computer_session, phone_session = phone.sessions()
    longest_command = max(COMMANDS, key=len)
    longest_header = len("65535,") * pairing.MAX_VERSIONS + len(str(pairing.MAX_JSON_INTEGER)) + 64
    for sender, kind in ((computer_session, "remote.events"), (phone_session, longest_command)):
        text = sender.seal(kind, bytes(protocol.MAX_PLAINTEXT_BYTES))
        assert len(text) + longest_header < protocol.MAX_WIRE_BYTES
    ids = dict.fromkeys(phone.IDS, "i" * 200)
    head = phone.command("chats.deny", {}, ids=ids, counter=pairing.MAX_JSON_INTEGER).partition(b"\n")[0]
    assert len(head) + 1 + protocol.MAX_COMMAND_BODY_BYTES < protocol.MAX_PLAINTEXT_BYTES
    parts = protocol.to_parts(bytes(3 * protocol.MAX_PLAINTEXT_BYTES))
    assert max(map(len, parts)) == protocol.MAX_PLAINTEXT_BYTES


def test_the_bytes_of_a_body_are_the_real_limit() -> None:
    """A text inside its own limit is still refused when the body has too many bytes."""
    body = {"client_turn_id": "t", "text": "中" * 100_000}
    protocol._check(body, COMMANDS["chats.send"].body)
    read_refused("too_large", "chats.send", phone.command("chats.send", body))
    room = protocol.MAX_COMMAND_BODY_BYTES - len(b'{"client_turn_id":"t","text":""}')
    fits = {**body, "text": "中" * (room // 3) + "a" * (room % 3)}
    assert read("chats.send", phone.command("chats.send", fits)).body == fits
    read_refused("too_large", "chats.send", phone.command("chats.send", {**fits, "text": fits["text"] + "a"}))


def test_one_file_part_fits_into_a_message() -> None:
    """The largest part of a file is one session message."""
    data = pairing.to_base64(bytes(protocol.FILE_PART_BYTES))
    body = {"transfer_id": "a" * 200, "index": 9_999, "data": data}
    computer_session, phone_session = phone.sessions()
    text = phone_session.seal("attachments.part", phone.command("attachments.part", body))
    assert phone.channel(computer_session).read(text).body == body
    more = {**body, "data": pairing.to_base64(bytes(protocol.FILE_PART_BYTES + 1))}
    read_refused("malformed", "attachments.part", phone.command("attachments.part", more))
    file = {"kind": "image", "size": 1, "version": "v", "data": data, "cut": False}
    assert len(phone.channel().result("id", "files.read", Result(Code.OK, file))) == 1


def test_normal_file_names_are_accepted() -> None:
    """The strict form of a file name does not refuse what people have."""
    body = phone.sample(COMMANDS["attachments.begin"].body)
    for name in ("IMG_0001.HEIC", ".env.example", "דוח (סופי) v1.2.pdf", "console.log", "com10.txt", "a" * 255):
        read("attachments.begin", phone.command("attachments.begin", {**body, "name": name}))


def test_refusal_of_a_stale_git_command_has_the_new_status() -> None:
    """The phone can show the new state with no second command."""
    computer_session, phone_session = phone.sessions()
    status = phone.sample(protocol.GIT_STATUS)
    failed = Result(Code.FAILED, {"status": status}, "changed", "The branch changed.")
    text = phone.channel(computer_session).result("id", "git.commit", failed)[0]
    received = phone.PhoneChannel(phone_session).receive(text)
    assert received is not None
    assert (received[1]["reason"], received[2]) == ("changed", {"status": status})


def test_python_reads_the_commands_of_swift() -> None:
    """Python opens the messages of Swift and accepts its signatures."""
    computer = phone.channel()
    commands = [computer.read(text) for text in SWIFT["texts"]]
    assert [command.type for command in commands] == ["chats.list", "chats.send", "chats.approve", "git.commit"]
    assert commands[1].body["text"] == SWIFT["text"]
    check_approval(commands[2], APPROVAL, "chat-1")
