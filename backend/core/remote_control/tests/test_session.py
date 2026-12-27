"""Tests for encrypted sessions, with the phone side of the vector generator."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

from core.remote_control import pairing, session
from core.remote_control.pairing import PairedPhone
from core.remote_control.session import ComputerHandshake, Session

from .test_pairing import SCHEMA, SWIFT, VECTORS, clock, refused, vectors

__all__ = ["clock"]

SESSION = VECTORS["session"]


def paired_phone(name: str = "") -> PairedPhone:
    """Make the stored phone with the test keys.

    Args:
        name: The phone name.

    Returns:
        The phone.
    """
    device_key = pairing.public_key_bytes(vectors.DEVICE_KEY)
    command_key = pairing.public_key_bytes(vectors.COMMAND_KEY)
    return PairedPhone(
        phone_id=pairing.phone_id_for(device_key, command_key),
        name=name or vectors.PHONE_NAME,
        account=vectors.ACCOUNT,
        device_key=device_key,
        command_key=command_key,
    )


def handshake(stored: list[PairedPhone] | None = None) -> ComputerHandshake:
    """Make a computer with the fixed session id.

    Args:
        stored: The phones that are paired now.

    Returns:
        A new handshake.
    """
    phones = [paired_phone()] if stored is None else stored
    with vectors.fixed_randomness():
        return ComputerHandshake(vectors.COMPUTER_KEY, paired_phone(), lambda phone: phone in phones)


def hello(computer: ComputerHandshake) -> str:
    """Make the hello with the fixed one-time key.

    Args:
        computer: The handshake.

    Returns:
        Message 1.
    """
    with vectors.fixed_randomness():
        return computer.hello()


def open_pair(stored: list[PairedPhone] | None = None) -> tuple[Session, Session]:
    """Open a session with fresh keys on both sides.

    Args:
        stored: The phones that are paired now.

    Returns:
        The session of the computer and of the phone.
    """
    phones = [paired_phone()] if stored is None else stored
    computer = ComputerHandshake(vectors.COMPUTER_KEY, paired_phone(), lambda phone: phone in phones)
    phone = vectors.PhoneHandshake(one_time_key=session._new_one_time_key())
    finish, computer_session = computer.finish(phone.answer(computer.hello()))
    return computer_session, phone.finish(finish)


def test_messages_go_both_ways() -> None:
    """Both sides read each other, and the server sees no body."""
    computer, phone = open_pair()
    assert computer.session_id == phone.session_id
    assert computer.version == phone.version == 1
    for sender, receiver in ((phone, computer), (computer, phone)):
        for counter, body in enumerate((b"hidden words", b"", b"x" * session.MAX_BODY_BYTES), 1):
            text = sender.seal("chats.send", body)
            assert b"hidden words" not in text.encode()
            assert pairing.to_base64(b"hidden words") not in text
            opened = receiver.open(text)
            assert (opened.type, opened.body, opened.counter, opened.missed) == ("chats.send", body, counter, 0)


def test_vectors_run_on_the_computer() -> None:
    """The fixed run gives the fixed bytes."""
    computer = handshake()
    assert hello(computer) == SESSION["hello"]
    with vectors.fixed_randomness():
        finish, opened = computer.finish(SESSION["answer"])
    assert finish == SESSION["finish"]
    message = SESSION["to_computer"]
    assert opened.open(message["wire"]).body.hex() == message["body"]
    reply = SESSION["to_phone"]
    assert opened.seal(reply["type"], bytes.fromhex(reply["body"])) == reply["wire"]


@pytest.mark.parametrize(
    "case",
    [case for case in VECTORS["invalid"] if case["step"] == "answer"],
    ids=lambda case: case["name"],
)
def test_computer_refuses_a_bad_answer(case: dict[str, str]) -> None:
    """A wrong phone, old keys or a changed version list open no session.

    Row: someone takes the phone session token. An error ends the handshake.

    Args:
        case: One invalid vector.
    """
    computer = handshake()
    hello(computer)
    refused(case["error"], computer.finish, case["wire"])
    refused("wrong_state", computer.finish, SESSION["answer"])


@pytest.mark.parametrize(
    "case",
    [case for case in VECTORS["invalid"] if case["step"] in ("hello", "finish")],
    ids=lambda case: case["name"],
)
def test_phone_refuses_a_bad_session_message(case: dict[str, str]) -> None:
    """The phone side of the generator gives the codes that Swift must give.

    Args:
        case: One invalid vector.
    """
    phone = vectors.PhoneHandshake()
    if case["step"] == "finish":
        phone.answer(SESSION["hello"])
        refused(case["error"], phone.finish, case["wire"])
    else:
        refused(case["error"], phone.answer, case["wire"])


def fixed_sessions() -> dict[str, Session]:
    """Open the session of the vectors on both sides.

    Returns:
        The session by the side that has it.
    """
    computer = handshake()
    phone = vectors.PhoneHandshake()
    finish, computer_session = computer.finish(phone.answer(hello(computer)))
    return {"computer": computer_session, "phone": phone.finish(finish)}


@pytest.mark.parametrize(
    "case",
    [case for case in VECTORS["invalid"] if case["step"].startswith("to_")],
    ids=lambda case: case["name"],
)
def test_changed_message_is_refused_and_changes_nothing(case: dict[str, str]) -> None:
    """A changed byte is refused, and the true message still opens (row: our server reads content).

    Args:
        case: One invalid vector.
    """
    receiver = fixed_sessions()[case["side"]]
    refused(case["error"], receiver.open, case["wire"])
    assert receiver.open(SESSION[case["step"]]["wire"]).missed == 0


def test_repeated_and_old_messages_are_refused() -> None:
    """A counter works once, and only upwards. A gap is told."""
    computer, phone = open_pair()
    first, second, third, fourth = (phone.seal("chats.send", b"%d" % number) for number in range(4))
    assert computer.open(first).missed == 0
    refused("replayed", computer.open, first)
    assert computer.open(third).missed == 1
    refused("replayed", computer.open, second)
    refused("replayed", computer.open, third)
    assert computer.open(fourth).missed == 0


def test_message_of_another_session_is_refused() -> None:
    """Old keys do not open or make messages of a new session (row: someone gets a key later)."""
    old_computer, old_phone = open_pair()
    computer, _ = open_pair()
    text = old_phone.seal("chats.send", b"old")
    refused("wrong_session", computer.open, text)
    header = {**json.loads(text)["header"], "session_id": pairing.to_base64(computer.session_id)}
    refused("bad_message", computer.open, vectors.edited(text, header=header))
    old_computer.close()
    refused("closed", old_computer.open, text)


def test_each_session_has_new_keys() -> None:
    """The same paired keys give a new id and a new one-time key each time."""
    hellos = [
        json.loads(ComputerHandshake(vectors.COMPUTER_KEY, paired_phone(), lambda _: True).hello()) for _ in range(3)
    ]
    assert len({item["session_id"] for item in hellos}) == 3
    assert len({item["one_time_key"] for item in hellos}) == 3


def test_handshake_steps_work_once_and_in_order() -> None:
    """No step runs twice or too early."""
    computer = handshake()
    refused("wrong_state", computer.finish, SESSION["answer"])
    hello(computer)
    refused("wrong_state", computer.hello)
    computer.finish(SESSION["answer"])
    refused("wrong_state", computer.finish, SESSION["answer"])
    assert computer._one_time_key is None


def test_removed_phone_is_refused() -> None:
    """Removal stops a new session, a handshake and an open session (row: someone takes the open phone)."""
    refused("removed", handshake(stored=[]).hello)

    stored = [paired_phone()]
    computer = handshake(stored)
    hello(computer)
    stored.clear()
    refused("removed", computer.finish, SESSION["answer"])

    stored = [paired_phone()]
    opened, phone = open_pair(stored)
    text = phone.seal("chats.send", b"x")
    stored.clear()
    refused("removed", opened.open, text)
    stored.append(paired_phone())
    refused("removed", opened.seal, "chats.event", b"x")
    assert opened._send_key is None
    assert opened._receive_key is None


def test_stored_phone_with_other_keys_is_refused() -> None:
    """A changed record does not match its own id."""
    other = pairing.public_key_bytes(vectors.OTHER_KEY)
    for changed in (replace(paired_phone(), device_key=other), replace(paired_phone(), command_key=other)):
        refused("wrong_phone", ComputerHandshake, vectors.COMPUTER_KEY, changed, lambda _: True)


@pytest.mark.parametrize("moved", ["now", "wall"])
def test_session_ends_after_24_hours(clock: SimpleNamespace, moved: str) -> None:
    """Both directions stop on either clock, and the keys are gone.

    Args:
        clock: The fake clocks.
        moved: The clock that moves.
    """
    computer, phone = open_pair()
    text = phone.seal("chats.send", b"x")
    start = getattr(clock, moved)
    setattr(clock, moved, start + 24 * 3600 - 1)
    computer.open(text)
    setattr(clock, moved, start + 24 * 3600)
    refused("expired", computer.seal, "chats.event", b"x")
    refused("expired", phone.seal, "chats.send", b"x")
    setattr(clock, moved, start)
    refused("expired", computer.open, text)
    assert computer._send_key is None
    assert computer._receive_key is None


def test_idle_session_drops_its_keys(clock: SimpleNamespace) -> None:
    """The owner can end a session that nobody uses, without a message.

    Args:
        clock: The fake clocks.
    """
    computer, closed = open_pair()
    assert not computer.is_expired()
    assert computer._send_key is not None
    closed.close()
    clock.now += 24 * 3600
    assert computer.is_expired()
    assert computer._send_key is None
    assert computer._receive_key is None
    clock.now -= 3600
    assert computer.is_expired()
    assert not closed.is_expired()
    refused("closed", closed.seal, "chats.send", b"x")


def test_late_answer_is_refused(clock: SimpleNamespace) -> None:
    """An answer must come in 60 seconds.

    Args:
        clock: The fake clocks.
    """
    computer = handshake()
    hello(computer)
    clock.now += 60
    refused("expired", computer.finish, SESSION["answer"])


def test_close_stops_both_directions() -> None:
    """Every use after the end is refused."""
    computer, phone = open_pair()
    text = phone.seal("chats.send", b"x")
    computer.close()
    computer.close()
    refused("closed", computer.open, text)
    refused("closed", computer.seal, "chats.event", b"x")


def test_seal_refuses_a_bad_type_a_large_body_and_a_full_counter() -> None:
    """The limits hold before anything is encrypted, and no counter is lost."""
    computer, _ = open_pair()
    for message_type in ("", "Chats", "chats send", "chats.send\n", "a" * 65, "é"):
        refused("malformed", computer.seal, message_type, b"")
    refused("too_large", computer.seal, "chats.event", bytes(session.MAX_BODY_BYTES + 1))
    assert json.loads(computer.seal("chats.event", b""))["header"]["counter"] == 1
    computer._sent = pairing.MAX_JSON_INTEGER
    refused("session_full", computer.seal, "chats.event", b"")
    refused("too_large", computer.open, " " * (session.MAX_MESSAGE_WIRE_BYTES + 1))


def test_threads_never_share_a_nonce() -> None:
    """Many threads that send at once get different counters."""
    computer, _ = open_pair()
    texts: list[str] = []

    def send() -> None:
        """Send 50 messages."""
        texts.extend(computer.seal("chats.event", b"x") for _ in range(50))

    threads = [threading.Thread(target=send) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(json.loads(text)["header"]["counter"] for text in texts) == list(range(1, 401))


def test_no_key_in_a_repr() -> None:
    """No object of a session prints a key or a body."""
    computer, phone = open_pair()
    opened: Any = computer.open(phone.seal("chats.send", b"hidden words"))
    assert "hidden" not in repr(opened)
    assert "one_time" not in repr(computer._values)


def test_python_reads_and_writes_the_session_of_swift() -> None:
    """Python verifies the signature of Swift, opens its message, and Swift signs like the computer."""
    computer = handshake()
    assert json.loads(hello(computer)) == json.loads(SWIFT["hello"])
    _, opened = computer.finish(SWIFT["answer"])
    message = opened.open(SWIFT["to_computer"]["wire"])
    assert (message.type, message.body.hex()) == (SWIFT["to_computer"]["type"], SWIFT["to_computer"]["body"])

    phone = vectors.PhoneHandshake(one_time_key=vectors.make_test_key("swift one-time key"))
    phone.answer(SWIFT["hello"])
    reply = phone.finish(SWIFT["finish"]).open(SWIFT["to_phone"]["wire"])
    assert (reply.type, reply.body.hex()) == (SWIFT["to_phone"]["type"], SWIFT["to_phone"]["body"])


def test_the_schema_has_the_size_limits_of_the_code() -> None:
    """The largest message matches the schema, and one more byte does not."""
    validator = jsonschema.Draft202012Validator(SCHEMA)
    _, phone = open_pair()
    message = json.loads(phone.seal("chats.send", bytes(session.MAX_BODY_BYTES)))
    assert validator.is_valid(message)
    larger = {**message, "header": {**message["header"], "size": session.MAX_BODY_BYTES + 1}}
    assert not validator.is_valid(larger)
    assert not validator.is_valid({**message, "ciphertext": message["ciphertext"] + "A"})
