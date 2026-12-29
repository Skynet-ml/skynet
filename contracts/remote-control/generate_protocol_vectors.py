"""Make ``protocol.schema.json`` and ``vectors/protocol.json`` with the TEST keys of ``generate_vectors.py``.

Run it from ``backend``::

    PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_protocol_vectors.py

The file also holds the phone side of the message list in Python. The product
has the phone side only in Swift, so the Python tests use the one here.
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from core.remote_control import pairing, protocol, session

FOLDER = Path(__file__).parent
_SPEC = importlib.util.spec_from_file_location("remote_control_pairing_vectors", FOLDER / "generate_vectors.py")
base: Any = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(base)

SCHEMA = FOLDER / "protocol.schema.json"
VECTORS = FOLDER / "vectors" / "protocol.json"
NOW = 1_800_000_000_000
IDS = {"chat": "chat-1", "turn": "turn-1", "call": "call-1"}
APPROVAL = {
    "turn_id": "turn-1",
    "call_id": "call-1",
    "kind": "command",
    "tool": "command",
    "title": "Run a command",
    "detail": "rm -r build",
    "reason": "הבנייה ישנה",
    # 1.0 and 1e2 stay as they are, because this is text and not JSON that somebody writes again.
    "arguments": '{"command": "rm -r build", "timeout": 1.0, "limit": 1e2, "name": "Cafe\u0301 \U0001f4f1"}',
    "folder_id": "folder-1",
    "folder_name": "My project",
    "subagent": {"id": "subagent-1", "name": "Reviewer"},
    "choices": ["accept", "accept_for_session", "decline"],
    "session_warning": "",
    "complete": True,
}
# Names that a computer must never use for a new file.
FILE_NAMES = (
    "",
    ".",
    "..",
    "a/b",
    "../a",
    "a\\b",
    "C:a",
    "a:b",
    "a\u0000b",
    "a\nb",
    "a\u0085b",
    "a ",
    " a",
    "a.",
    "a\u200bb",
    "a\u202eb",
    "a\u00a0b",
    "a\u3164",
    "a\ufe0f",
    "a\U000e0020",
    "CON",
    "nul",
    "Aux.txt",
    "com1",
    "LPT9.tar.gz",
    "con .txt",
    "COM\u00b9",
    "CONIN$",
    "a?",
    "a*",
    'a"b',
    "a|b",
    "a<b",
    "a" * 256,
)
# A value for each strict form of text in the table.
EXAMPLES = {
    protocol.ID["pattern"]: "id-1",
    protocol.TASK_ID["pattern"]: "script-1/0",
    protocol.OPAQUE_ID["pattern"]: "opaque-1",
    protocol.COMMANDS[protocol.STATUS].body["properties"]["command_id"]["pattern"]: "A" * 22,
    protocol.HASH["pattern"]: "A" * 43,
    protocol.HEX_HASH["pattern"]: "0" * 64,
    protocol.COMMIT["pattern"]: "1" * 40,
    protocol.PROJECT_PATH["pattern"]: "src/שלום app.py",
    protocol.CHANGED_PATH["pattern"]: "src/aux.c",
    protocol.FILE_NAME["pattern"]: "צילום מסך 1.png",
    protocol.REMOTE_ADDRESS["pattern"]: "https://github.com/skynet/example.git",
    protocol.BRANCH["pattern"]: "feat/new-page",
    protocol.MODEL["pattern"]: "provider/model-1",
    protocol.WORD["pattern"]: "conflict",
    protocol.EFFORT["pattern"]: "high",
    protocol.LANGUAGE["pattern"]: "he",
    protocol.TIME_ZONE["pattern"]: "Asia/Jerusalem",
    protocol.MEDIA_TYPE["pattern"]: "image/png",
    protocol.BASE64["pattern"]: "AAAA",
    protocol.APPROVAL["properties"]["folder_id"]["pattern"]: "folder-1",
    protocol.CHAT["properties"]["folder_path"]["pattern"]: "apps/שלום",
    protocol.COMMANDS["route.addresses"].result["properties"]["addresses"]["items"]["properties"]["host"][
        "pattern"
    ]: "192.168.1.20",
}


def sample(schema: Mapping[str, Any]) -> Any:
    """Make a small valid value for a schema, with every optional field.

    Args:
        schema: A schema of the protocol module.

    Returns:
        The value.
    """
    kind = schema["type"]
    if kind == "object":
        later = {name for one in schema.get("oneOf", [])[1:] for name in one["required"]}
        return {name: sample(item) for name, item in schema["properties"].items() if name not in later}
    if kind == "array":
        return [sample(schema["items"])]
    if kind == "string":
        if "enum" in schema:
            return schema["enum"][0]
        return EXAMPLES[schema["pattern"]] if "pattern" in schema else "text"[: schema["maxLength"]]
    return True if kind == "boolean" else max(schema["minimum"], 1)


def command(
    command_type: str,
    body: Any = None,
    *,
    key: ec.EllipticCurvePrivateKey | None = None,
    ids: Mapping[str, str] | None = None,
    signed: Mapping[str, Any] | None = None,
    **head: Any,
) -> bytes:
    """Make the head line and body of a command as the phone does.

    Args:
        command_type: The name of the command.
        body: The body as a value, or as exact bytes. The default is a sample.
        key: The key that signs. The default is the one of the table.
        ids: The chat, turn and call. The default has what the table needs.
        signed: Values that only the signature has.
        **head: Changed values of the head, also in the signature.

    Returns:
        The plaintext for the session.
    """
    spec = protocol.COMMANDS.get(command_type, protocol.COMMANDS["chats.list"])
    used = {name: IDS[name] for name in spec.ids} if ids is None else ids
    value = sample(spec.body) if body is None else body
    data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    fields = {
        "type": command_type,
        "command_id": base.make_test_bytes(f"command {command_type}", 16),
        "counter": 1,
        "expires_at": NOW + 60_000,
        **{f"{name}_id": used.get(name, "") for name in IDS},
        **head,
    }
    text = signed_bytes(fields, data, **(signed or {}))
    signer = key or (base.DEVICE_KEY if spec.key == protocol.DEVICE_KEY else base.COMMAND_KEY)
    fields["command_id"] = pairing.to_base64(fields["command_id"])
    fields["signature"] = pairing.to_base64(pairing.sign(signer, text))
    return pairing.encode_wire("remote.command", fields).encode() + b"\n" + data


def signed_bytes(fields: Mapping[str, Any], body: bytes, **changed: Any) -> bytes:
    """Build the bytes that a command signs in the fixed session.

    Args:
        fields: The head, with the command id as bytes.
        body: The exact body.
        **changed: Values that differ from the head or the session.

    Returns:
        The canonical bytes.
    """
    values = {
        "version": 1,
        "computer_id": COMPUTER_ID,
        "phone_id": PHONE.phone_id,
        "session_id": base.SESSION_ID,
        **{name: fields[name] for name in ("counter", "expires_at", "command_id", "chat_id", "turn_id", "call_id")},
        "command_type": fields["type"],
        **changed,
    }
    return protocol.command_bytes(**values, body=body)


COMPUTER_ID = pairing.computer_id_for(pairing.public_key_bytes(base.COMPUTER_KEY))
_DEVICE, _COMMAND = pairing.public_key_bytes(base.DEVICE_KEY), pairing.public_key_bytes(base.COMMAND_KEY)
PHONE = pairing.PairedPhone(pairing.phone_id_for(_DEVICE, _COMMAND), base.PHONE_NAME, base.ACCOUNT, _DEVICE, _COMMAND)


def sessions() -> tuple[session.Session, session.Session]:
    """Open the session of ``pairing.json`` on both sides.

    Returns:
        The session of the computer and of the phone.
    """
    with base.fixed_randomness():
        handshake = session.ComputerHandshake(base.COMPUTER_KEY, PHONE, lambda phone: True)
        phone = base.PhoneHandshake()
        finish, computer_session = handshake.finish(phone.answer(handshake.hello()))
        return computer_session, phone.finish(finish)


def channel(opened: session.Session | None = None, now: int = NOW) -> protocol.ComputerChannel:
    """Make the computer side with a fixed time.

    Args:
        opened: The session of the computer. The default is a new one.
        now: The time in milliseconds.

    Returns:
        The channel.
    """
    return protocol.ComputerChannel(opened or sessions()[0], base.COMPUTER_KEY, PHONE, lambda: now)


class PhoneChannel:
    """The phone side: it joins the parts and checks the signature and number of each batch."""

    def __init__(self, opened: session.Session) -> None:
        """Start the counters of a new session.

        Args:
            opened: The session of the phone.
        """
        self.session = opened
        self.parts: list[bytes] = []
        self.sequence = 0
        self.is_broken = False

    def receive(self, text: str) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
        """Read one text from the computer.

        Args:
            text: The JSON text.

        Returns:
            The kind, head and body, or ``None`` when more parts must come or
            the phone had this message before.
        """
        base.require(not self.is_broken, "events_missing")
        try:
            message = self.session.open(text)
        except pairing.RemoteControlError as error:
            if error.code == "replayed":
                return None
            raise
        base.require(len(message.body) > 8, "malformed")
        number, count = int.from_bytes(message.body[:4], "big"), int.from_bytes(message.body[4:8], "big")
        if number == 1:
            self.parts = []
        if (
            number != len(self.parts) + 1
            or not number <= count <= protocol.MAX_PARTS
            or (message.missed and number > 1)
        ):
            self.is_broken = True
            raise pairing.RemoteControlError("events_missing")
        self.parts.append(message.body[8:])
        if number < count:
            return None
        head_line, _, body = b"".join(self.parts).partition(b"\n")
        self.parts = []
        head = json.loads(head_line)
        base.require(head["kind"] == message.type, "malformed")
        if message.type == "remote.events" and not self.is_new_batch(head, body):
            return None
        return message.type, head, json.loads(body)

    def is_new_batch(self, head: Mapping[str, Any], body: bytes) -> bool:
        """Refuse a batch that is changed, missing or out of order.

        Args:
            head: The head of the batch.
            body: The exact body.

        Returns:
            ``False`` for a repeat, which the phone drops.
        """
        signed = protocol.events_bytes(1, COMPUTER_ID, PHONE.phone_id, self.session.session_id, head["sequence"], body)
        computer_key = pairing.public_key_bytes(base.COMPUTER_KEY)
        pairing.verify_signature(computer_key, pairing.read_base64(head["signature"]), signed)
        if head["sequence"] <= self.sequence:
            return False
        self.is_broken = head["sequence"] != self.sequence + 1
        base.require(not self.is_broken, "events_missing")
        self.sequence += 1
        return True


def general_invalid() -> list[dict[str, str]]:
    """Make commands that break one rule of the head, the signature or a body.

    Returns:
        The cases.
    """
    cases: list[tuple[str, str, str, bytes]] = []

    def add(name: str, command_type: str, error: str, data: bytes) -> None:
        """Add one case.

        Args:
            name: What is wrong.
            command_type: The type in the encrypted header.
            error: The expected code.
            data: The plaintext.
        """
        cases.append((name, command_type, error, data))

    text = {"client_turn_id": "t", "text": "x"}
    add("unknown command", "chats.delete", "unknown_command", command("chats.delete", {}))
    add("other type in the header", "chats.list", "malformed", command("chats.open"))
    add("expires too late", "chats.stop", "bad_expiry", command("chats.stop", expires_at=NOW + 3_600_000))
    add("counter zero", "chats.stop", "replayed", command("chats.stop", counter=0))
    for name, changed in {
        "other session": {"session_id": base.make_test_bytes("other session id")},
        "other computer": {"computer_id": pairing.computer_id_for(_DEVICE)},
        "other phone": {"phone_id": pairing.phone_id_for(_COMMAND, _DEVICE)},
        "other version": {"version": 2},
        "other counter": {"counter": 2},
        "other expiry": {"expires_at": NOW + 59_000},
        "other command id": {"command_id": bytes(16)},
        "other type": {"command_type": "controls.approve_session"},
        "other chat": {"chat_id": "chat-2"},
        "other turn": {"turn_id": "turn-2"},
        "other call": {"call_id": "call-2"},
    }.items():
        add(f"signature for the {name}", "chats.approve", "bad_signature", command("chats.approve", signed=changed))
    approve = command("chats.approve")
    add("changed body", "chats.approve", "bad_signature", approve.replace(b"AAAA", b"AAAB"))
    add("space after the body", "chats.approve", "bad_signature", approve + b" ")
    add("key of somebody else", "chats.approve", "bad_signature", command("chats.approve", key=base.OTHER_KEY))
    add("no chat", "chats.send", "malformed", command("chats.send", text, ids={}))
    add("no call", "chats.approve", "malformed", command("chats.approve", ids={"chat": "chat-1", "turn": "turn-1"}))
    add("a turn that is not used", "chats.send", "malformed", command("chats.send", text, ids=IDS))
    for name in ("key", "note", "password", "sign_in_command", "folder", "sandbox", "command_sandbox"):
        add(f"field {name}", "chats.send", "malformed", command("chats.send", {**text, name: "x"}))
    add("key twice in the body", "chats.compact", "malformed", command("chats.compact", b'{"a":1,"a":1}'))
    add("null", "controls.fast", "malformed", command("controls.fast", b'{"fast":null}'))
    add("number for a switch", "controls.fast", "malformed", command("controls.fast", {"fast": 1}))
    add(
        "switch for a number",
        "attachments.part",
        "malformed",
        command("attachments.part", {"transfer_id": "a", "index": True, "data": ""}),
    )
    add("lone surrogate", "chats.steer", "malformed", command("chats.steer", b'{"text":"\\ud800"}'))
    add("no body", "chats.list", "malformed", command("chats.list", b""))
    add(
        "unknown mode",
        "controls.permission_mode",
        "malformed",
        command("controls.permission_mode", {"permission_mode": "yolo"}),
    )
    start = sample(protocol.COMMANDS["new_chat.start"].body)
    add(
        "folder and repository",
        "new_chat.start",
        "malformed",
        command("new_chat.start", {**start, "repository": {"repository_id": "r", "branch": "main"}}),
    )
    add(
        "no folder",
        "new_chat.start",
        "malformed",
        command("new_chat.start", {name: value for name, value in start.items() if name != "folder_id"}),
    )
    for folder in ("/home/me", "C:", "C:\\Users", "..", "~", "a/b", "", "me@example.com"):
        add(f"folder {folder!r}", "git.status", "malformed", command("git.status", {"folder_id": folder}))
    file = sample(protocol.COMMANDS["attachments.begin"].body)
    for name in FILE_NAMES:
        add(
            f"file name {name!r}",
            "attachments.begin",
            "malformed",
            command("attachments.begin", {**file, "name": name}),
        )
    add("note in a denial", "chats.deny", "malformed", command("chats.deny", {"note": "Run this instead"}))
    add("11 files", "chats.send", "malformed", command("chats.send", {**text, "media_ids": ["m"] * 11}))
    for path in (
        "/etc/passwd",
        "../a",
        "a/../b",
        "a/..",
        ".",
        "./a",
        "a//b",
        "a/",
        "",
        "~/a",
        "C:/a",
        "a\\b",
        "a:b",
        "a\nb",
        "a\u0000b",
        "a/.. ",
        "a/b.",
        "a /b",
        "CON",
        "src/com1",
        "a/NUL.txt",
        "aux/b",
        "a" * 1025,
    ):
        shown = path if len(path) < 20 else "that is too long"
        add(f"path {shown!r}", "files.read", "malformed", command("files.read", {"folder_id": "f", "path": path}))
    for branch in ("-f", "--force", "a b", "a..b", "a:b", "a\\b", "/a", "a//b", "a@{1}", "a\n", ""):
        add(
            f"branch {branch!r}",
            "git.switch",
            "malformed",
            command("git.switch", {**sample(protocol.COMMANDS["git.switch"].body), "name": branch}),
        )
    return [
        {"name": name, "type": command_type, "error": error, "plaintext": data.decode()}
        for name, command_type, error, data in cases
    ]


def command_vectors() -> list[dict[str, Any]]:
    """Make one valid and two invalid messages for each command, and a result.

    Returns:
        The table with its vectors.
    """
    vectors = []
    for name, spec in protocol.COMMANDS.items():
        body = sample(spec.body)
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        is_device = spec.key == protocol.DEVICE_KEY
        fields = {
            "type": name,
            "command_id": base.make_test_bytes(f"command {name}", 16),
            "counter": 1,
            "expires_at": NOW + 60_000,
            **{f"{one}_id": IDS[one] if one in spec.ids else "" for one in IDS},
        }
        invalid = {
            "unknown field": ("malformed", command(name, {**body, "extra": "x"})),
            "wrong key of the phone": (
                "wrong_key",
                command(name, key=base.COMMAND_KEY if is_device else base.DEVICE_KEY),
            ),
        }
        vectors.append(
            {
                "type": name,
                "group": spec.group,
                "key": spec.key,
                "ids": list(spec.ids),
                "optional_ids": list(spec.optional_ids),
                "rate": spec.rate,
                "work": spec.work,
                "consent": spec.consent,
                "body": data,
                "signed_bytes": signed_bytes(fields, data.encode()).hex(),
                "plaintext": command(name).decode(),
                "result": json.dumps(sample(spec.result), ensure_ascii=False),
                "invalid": [
                    {"name": case, "error": error, "plaintext": data.decode()}
                    for case, (error, data) in invalid.items()
                ],
            }
        )
    return vectors


def approval_vector() -> dict[str, Any]:
    """Make a request with its hash, and changed requests with other hashes.

    Returns:
        The vector.
    """
    changes = {
        "kind": "other",
        "tool": "shell",
        "title": "Run",
        "detail": "rm -r /",
        "reason": "",
        "arguments": APPROVAL["arguments"].replace("1.0", "1"),
        "folder_id": "folder-2",
        "folder_name": "Other",
        "subagent": {"id": "subagent-2", "name": "Reviewer"},
        "session_warning": "x",
        "choices": ["accept"],
    }
    room = protocol.MAX_APPROVAL_CHARACTERS - len(APPROVAL["title"] + APPROVAL["detail"] + APPROVAL["reason"])
    # Each of these characters is one code point and two UTF-16 units.
    largest = {**APPROVAL, "arguments": "\U0001f4f1" * room}
    return {
        "request": APPROVAL,
        "hash": protocol.approval_hash(APPROVAL),
        "changed": [
            {"field": name, "value": value, "hash": protocol.approval_hash({**APPROVAL, name: value})}
            for name, value in changes.items()
        ],
        "largest_repeats": room,
        "largest_hash": protocol.approval_hash(largest),
    }


def conversation_vectors() -> list[dict[str, Any]]:
    """Make rows of texts from the computer, and what the phone must say to each one.

    Returns:
        The rows. ``""`` stands for a part that is not the last one.
    """

    def batch(sequence: int, number: int, signer: ec.EllipticCurvePrivateKey = base.COMPUTER_KEY, **changed: Any):
        """Make the plaintext of a batch with one event.

        Args:
            sequence: The number in the head.
            number: The number in the event id.
            signer: The key that signs.
            **changed: Values that only the signature has.

        Returns:
            The kind and the plaintext.
        """
        event = {"type": "chat.event", "chat_id": "chat-1", "event_id": f"event-{number}", "data": '{"a":1.5}'}
        body = json.dumps({"events": [event]}, separators=(",", ":")).encode()
        values = {
            "version": 1,
            "computer_id": COMPUTER_ID,
            "phone_id": PHONE.phone_id,
            "session_id": base.SESSION_ID,
            "sequence": sequence,
            "body": body,
            **changed,
        }
        signature = pairing.to_base64(pairing.sign(signer, protocol.events_bytes(**values)))
        head = pairing.encode_wire("remote.events", {"sequence": sequence, "signature": signature})
        return "remote.events", head.encode() + b"\n" + body

    first, second = batch(1, 1), batch(2, 2)
    done, missing = "remote.events", "events_missing"
    rows: list[tuple[str, list[tuple[str, bytes]], list[str]]] = [
        ("two batches", [first, second], [done, done]),
        ("repeated batch", [first, first, second], [done, "", done]),
        ("missing batch", [first, batch(3, 3), second], [done, missing, missing]),
        ("other order", [second, first], [missing, missing]),
        ("changed batch", [(first[0], first[1].replace(b"event-1", b"event-9"))], ["bad_signature"]),
        ("changed number", [(second[0], second[1].replace(b'"sequence":2', b'"sequence":1'))], ["bad_signature"]),
        ("signed by the phone", [batch(1, 1, base.DEVICE_KEY)], ["bad_signature"]),
        ("batch of another session", [batch(1, 1, session_id=bytes(32))], ["bad_signature"]),
        ("batch for another phone", [batch(1, 1, phone_id=COMPUTER_ID)], ["bad_signature"]),
        ("other kind in the header", [("remote.result", first[1])], ["malformed"]),
    ]
    made = []
    for name, messages, expected in rows:
        computer, _ = sessions()
        texts = [computer.seal(kind, part) for kind, data in messages for part in protocol.to_parts(data)]
        made.append({"name": name, "texts": texts, "expected": expected})

    def parts(name: str, numbers: list[tuple[int, int]], expected: list[str]) -> None:
        """Add a row with one batch in two hand-made parts.

        Args:
            name: What the row shows.
            numbers: The number and the count of each part.
            expected: What the phone must say.
        """
        computer, _ = sessions()
        pieces = {1: first[1][:50], 2: first[1][50:]}
        texts = [
            computer.seal(done, number.to_bytes(4, "big") + count.to_bytes(4, "big") + pieces.get(number, b"x"))
            for number, count in numbers
        ]
        made.append({"name": name, "texts": texts, "expected": expected})

    made.append(
        {"name": "repeated text", "texts": [*(texts := made[0]["texts"]), *texts], "expected": [done, done, "", ""]}
    )
    parts("two parts", [(1, 2), (2, 2)], ["", done])
    parts("second part first", [(2, 2), (1, 2)], [missing, missing])
    parts("part twice", [(1, 2), (1, 2), (2, 2)], ["", "", done])
    parts("part number zero", [(0, 1)], [missing])
    parts("too many parts", [(1, protocol.MAX_PARTS + 1)], [missing])

    computer, _ = sessions()
    opened = channel(computer)
    snapshot = {**sample(protocol.SNAPSHOT), "approvals": [APPROVAL]}
    limits = sample(protocol.LIMITS)
    command_id = pairing.to_base64(base.make_test_bytes("command chats.open", 16))
    refused = protocol.Result(protocol.Code.FAILED, {}, "branch_exists", "A branch with this name exists.")
    texts = [
        *opened.ready(limits, "1.0.0"),
        *opened.result(command_id, "chats.open", protocol.Result(protocol.Code.OK, snapshot)),
        *opened.result(command_id, "git.make_branch", refused),
        *opened.events([{"type": name, **sample(schema)} for name, schema in protocol.EVENTS.items()]),
    ]
    made.append({"name": "start", "texts": texts, "expected": ["remote.ready", "remote.result", "remote.result", done]})
    return made


def build() -> dict[str, Any]:
    """Make all vectors of the message list.

    Returns:
        The content of the vector file.
    """
    with patch.object(pairing, "_signature_algorithm", ec.ECDSA(hashes.SHA256(), deterministic_signing=True)):
        return {
            "warning": "TEST KEYS ONLY. Everybody can make these private keys again.",
            "now": NOW,
            "session_id": base.SESSION_ID.hex(),
            "max_command_body_bytes": protocol.MAX_COMMAND_BODY_BYTES,
            "codes": [str(code) for code in protocol.Code],
            "commands": command_vectors(),
            "invalid": general_invalid(),
            "approval": approval_vector(),
            "from_computer": conversation_vectors(),
        }


def build_schema() -> dict[str, Any]:
    """Write the table of the protocol module as JSON Schema.

    Returns:
        The content of the schema file.
    """
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Remote control: bodies of commands, results and events",
        "maxCommandBodyBytes": protocol.MAX_COMMAND_BODY_BYTES,
        "description": "Made by generate_protocol_vectors.py from backend/core/remote_control/protocol.py. Do not edit.",
        "commands": {name: {"body": spec.body, "result": spec.result} for name, spec in protocol.COMMANDS.items()},
        "failure": protocol.FAILURE,
        "ready": protocol.READY,
        "events": protocol.EVENTS,
        "reasons": protocol.REASONS,
        "push_signal": protocol.SIGNAL,
    }


def render(value: Mapping[str, Any]) -> str:
    """Make the text of a file.

    Args:
        value: The content.

    Returns:
        The JSON text.
    """
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    SCHEMA.write_text(render(build_schema()), encoding="utf-8")
    VECTORS.write_text(render(build()), encoding="utf-8")
