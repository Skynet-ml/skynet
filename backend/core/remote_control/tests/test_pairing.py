"""Tests for the pairing of a phone, with the phone side of the vector generator.

Each threat test says which row of the contract README it covers. The files in
``contracts/remote-control/vectors`` are also read by the Swift package.
"""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

from core.remote_control import pairing
from core.remote_control.pairing import ComputerPairing, RemoteControlError

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "remote-control"
_SPEC = importlib.util.spec_from_file_location("remote_control_vectors", CONTRACT / "generate_vectors.py")
assert _SPEC is not None
assert _SPEC.loader is not None
vectors: Any = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(vectors)

VECTORS = json.loads((CONTRACT / "vectors" / "pairing.json").read_text(encoding="utf-8"))
SWIFT = json.loads((CONTRACT / "vectors" / "pairing-swift.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((CONTRACT / "pairing.schema.json").read_text(encoding="utf-8"))
COMPUTER_PUBLIC_KEY = pairing.public_key_bytes(vectors.COMPUTER_KEY)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace both clocks with numbers that a test sets.

    Args:
        monkeypatch: The pytest patcher.

    Returns:
        An object with ``now`` (monotonic) and ``wall``.
    """
    fake = SimpleNamespace(now=1000.0, wall=5000.0)
    monkeypatch.setattr(pairing, "time", SimpleNamespace(monotonic=lambda: fake.now, time=lambda: fake.wall))
    return fake


def computer() -> ComputerPairing:
    """Make a computer with the fixed secret and nonce.

    Returns:
        A new pairing.
    """
    with vectors.fixed_randomness():
        return ComputerPairing(COMPUTER_PUBLIC_KEY, vectors.ACCOUNT)


def refused(code: str, step: Callable[..., object], *args: object) -> None:
    """Check that a step fails with one code.

    Args:
        code: The expected code.
        step: The function.
        *args: Its arguments.
    """
    with pytest.raises(RemoteControlError) as caught:
        step(*args)
    assert caught.value.code == code


def wrong_request() -> str:
    """Make a request with a wrong MAC.

    Returns:
        Message 2.
    """
    text = VECTORS["pairing"]["request"]
    return vectors.edited(text, mac=vectors.flipped(json.loads(text)["mac"]))


def test_vectors_are_what_the_generator_makes() -> None:
    """The committed file is the output of the committed generator."""
    assert vectors.render() == (CONTRACT / "vectors" / "pairing.json").read_text(encoding="utf-8")


def test_each_valid_message_matches_the_schema() -> None:
    """The schema accepts all eight message kinds and refuses an unknown field."""
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    validator = jsonschema.Draft202012Validator(SCHEMA)
    pair, session = VECTORS["pairing"], VECTORS["session"]
    texts = [pair[name] for name in ("offer", "request", "reveal", "result")]
    texts += [session[name] for name in ("hello", "answer", "finish")]
    texts += [session[name]["wire"] for name in ("to_computer", "to_phone")]
    assert len({json.loads(text)["kind"] for text in texts}) == len(SCHEMA["oneOf"]) == 8
    for text in texts:
        validator.validate(json.loads(text))
        assert not validator.is_valid({**json.loads(text), "note": "x"})


def test_labels_cannot_be_mixed() -> None:
    """No purpose label starts with another one, so no two byte forms are equal."""
    source = Path(pairing.__file__).read_text(encoding="utf-8")
    source += Path(pairing.__file__).with_name("session.py").read_text(encoding="utf-8")
    labels = sorted({part.split('"')[0] for part in source.split('"skynet-remote/')[1:]})
    assert len(labels) == 14
    assert not any(b.startswith(a) for a in labels for b in labels if a != b)


def test_canonical_form_is_exact() -> None:
    """The byte form is written out here by hand."""
    assert pairing.canonical("l", "é", b"\x01", 2, [3, 4], []) == (
        b"l" + b"\0\0\0\x02\xc3\xa9" + b"\0\0\0\x01\x01" + b"\0\0\0\x08" + b"\0" * 7 + b"\x02"
        b"\0\0\0\x02" + b"\0\0\0\x08" + b"\0" * 7 + b"\x03" + b"\0\0\0\x08" + b"\0" * 7 + b"\x04"
        b"\0\0\0\0"
    )


def test_allow_pairs_both_sides() -> None:
    """Both screens show the same digits, and "Allow" gives the phone to the caller."""
    pair = computer()
    phone = vectors.PhonePairing(vectors.SECRET)
    asked = pair.receive_request(phone.request(pair.offer()))
    assert asked.phone_name == vectors.PHONE_NAME
    assert phone.digits(asked.reveal) == asked.digits == VECTORS["pairing"]["digits"]
    stored, result = pair.allow()
    phone.finish(result, digits_confirmed=True)
    assert stored == pairing.PairedPhone(
        phone_id=VECTORS["pairing"]["phone_id"],
        name=vectors.PHONE_NAME,
        account=vectors.ACCOUNT,
        device_key=phone.device_key,
        command_key=phone.command_key,
    )


def test_secrets_are_random_and_not_in_a_repr() -> None:
    """Two codes differ, and no object prints its secret or digits."""
    first, second = (ComputerPairing(COMPUTER_PUBLIC_KEY, vectors.ACCOUNT) for _ in range(2))
    assert first.typing_code != second.typing_code
    assert json.loads(first.offer())["commitment"] != json.loads(second.offer())["commitment"]
    assert len(first._secret) * 8 == 128
    pair = computer()
    asked = pair.receive_request(VECTORS["pairing"]["request"])
    for shown in (repr(pair), repr(asked), repr(pair._pending)):
        assert asked.digits not in shown
        assert "secret" not in shown
        assert pair.typing_code not in shown


def test_offer_shows_no_secret() -> None:
    """The offer has neither the secret nor the nonce behind the commitment."""
    offer = computer().offer()
    for hidden in (vectors.SECRET, vectors.COMPUTER_NONCE):
        assert pairing.to_base64(hidden) not in offer
        assert hidden.hex() not in offer


@pytest.mark.parametrize(
    "case",
    [case for case in VECTORS["invalid"] if case["side"] == "computer" and case["step"] == "request"],
    ids=lambda case: case["name"],
)
def test_computer_refuses_a_bad_request(case: dict[str, str]) -> None:
    """A swapped key or a changed value stores nothing (row: our server swaps a key).

    Args:
        case: One invalid vector.
    """
    pair = computer()
    refused(case["error"], pair.receive_request, case["wire"])
    refused("wrong_state", pair.allow)


@pytest.mark.parametrize(
    "case",
    [case for case in VECTORS["invalid"] if case["side"] == "phone" and case["step"] in ("offer", "reveal", "result")],
    ids=lambda case: case["name"],
)
def test_phone_refuses_a_bad_pairing_message(case: dict[str, str]) -> None:
    """The phone side of the generator gives the codes that Swift must give.

    Args:
        case: One invalid vector.
    """
    phone = vectors.PhonePairing(vectors.SECRET, computer_id=VECTORS["pairing"]["computer_id"])
    steps = {"offer": phone.request, "reveal": phone.digits, "result": phone.finish}
    for name, step in steps.items():
        if name == case["step"]:
            refused(case["error"], step, case["wire"])
            return
        step(VECTORS["pairing"][name])


@pytest.mark.parametrize("case", VECTORS["strict_json"], ids=lambda case: case["name"])
def test_strict_json(case: dict[str, Any]) -> None:
    """The decoder accepts and refuses the same texts as Swift.

    Args:
        case: One text.
    """
    readers = {"session_id": pairing.read_exact(32), "signature": pairing.read_exact(64)}
    if case["accepted"]:
        read = pairing.decode_wire(case["wire"], "session.finish", readers)
        assert read["session_id"].hex() == VECTORS["session"]["session_id"]
    else:
        refused("malformed", pairing.decode_wire, case["wire"], "session.finish", readers)


def test_lone_surrogate_in_the_text_is_refused() -> None:
    """Python text can hold what UTF-8 cannot."""
    refused("malformed", computer().receive_request, "\ud800")


def test_used_secret_is_refused() -> None:
    """A second phone cannot use the code (row: someone sees the pairing code)."""
    pair = computer()
    pair.receive_request(VECTORS["pairing"]["request"])
    second = vectors.PhonePairing(vectors.SECRET, name="Second", device_key=vectors.OTHER_KEY)
    refused("used", pair.receive_request, second.request(pair.offer()))
    stored, _ = pair.allow()
    assert stored.name == vectors.PHONE_NAME
    refused("used", pair.receive_request, VECTORS["pairing"]["request"])
    refused("wrong_state", pair.allow)


def test_two_requests_at_once_give_one_phone() -> None:
    """The lock lets only one of many threads use the secret."""
    pair = computer()
    barrier, answers = threading.Barrier(8), []

    def send() -> None:
        """Send the valid request at the same time as the other threads."""
        barrier.wait()
        try:
            pair.receive_request(VECTORS["pairing"]["request"])
            answers.append("asked")
        except RemoteControlError as error:
            answers.append(error.code)

    threads = [threading.Thread(target=send) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == ["asked"] + ["used"] * 7


def test_wrong_value_with_the_secret_uses_the_secret() -> None:
    """A request that knows the secret ends the code, also when it is refused."""
    pair = computer()
    wrong = next(case for case in VECTORS["invalid"] if case["name"] == "request: other account")
    refused("wrong_account", pair.receive_request, wrong["wire"])
    refused("used", pair.receive_request, VECTORS["pairing"]["request"])


@pytest.mark.parametrize("moved", ["now", "wall"])
def test_late_secret_is_refused(clock: SimpleNamespace, moved: str) -> None:
    """The code ends after 5 minutes on either clock.

    Args:
        clock: The fake clocks.
        moved: The clock that moves.
    """
    pair = computer()
    start = getattr(clock, moved)
    setattr(clock, moved, start + 299.9)
    refused("bad_mac", pair.receive_request, wrong_request())
    setattr(clock, moved, start + 300)
    refused("expired", pair.receive_request, VECTORS["pairing"]["request"])
    setattr(clock, moved, start)
    refused("expired", pair.receive_request, VECTORS["pairing"]["request"])
    refused("wrong_state", pair.allow)


def test_wall_clock_set_back_gives_no_more_time(clock: SimpleNamespace) -> None:
    """The monotonic clock still ends the code.

    Args:
        clock: The fake clocks.
    """
    pair = computer()
    clock.wall -= 100_000
    clock.now += 300
    refused("expired", pair.receive_request, VECTORS["pairing"]["request"])


def test_sixth_try_is_refused() -> None:
    """After 5 wrong MACs a correct request comes too late."""
    pair = computer()
    for _ in range(5):
        refused("bad_mac", pair.receive_request, wrong_request())
    refused("too_many_tries", pair.receive_request, VECTORS["pairing"]["request"])
    refused("wrong_state", pair.allow)


def test_fifth_try_can_be_correct() -> None:
    """Four wrong tries and text that is no request do not end the code."""
    pair = computer()
    for _ in range(4):
        refused("bad_mac", pair.receive_request, wrong_request())
        refused("malformed", pair.receive_request, "{}")
    assert pair.receive_request(VECTORS["pairing"]["request"]).digits == VECTORS["pairing"]["digits"]


def test_no_allow_stores_nothing(clock: SimpleNamespace) -> None:
    """Without "Allow" no key leaves the module (row: someone takes the account).

    Args:
        clock: The fake clocks.
    """
    pair = computer()
    refused("wrong_state", pair.allow)
    asked = pair.receive_request(VECTORS["pairing"]["request"])
    assert set(vars(asked)) == {"phone_id", "phone_name", "digits", "reveal"}
    assert asked.phone_id == VECTORS["pairing"]["phone_id"]
    phone = vectors.PhonePairing(vectors.SECRET)
    phone.request(pair.offer())
    phone.digits(asked.reveal)
    refused("refused", phone.finish, pair.refuse())
    refused("wrong_state", pair.allow)

    late = computer()
    late.receive_request(VECTORS["pairing"]["request"])
    clock.now += 300
    refused("expired", late.allow)
    refused("wrong_state", late.allow)


@pytest.mark.parametrize("case", VECTORS["confirmations"], ids=lambda case: f"{case['code']}-{case['confirmed']}")
def test_phone_needs_the_person_for_a_typed_code(case: dict[str, Any]) -> None:
    """A typed code names no computer, so the person must compare the digits on the phone too.

    Args:
        case: The kind of code, the answer of the person, and the error.
    """
    computer_id = VECTORS["pairing"]["computer_id"] if case["code"] == "scanned" else None
    phone = vectors.PhonePairing(vectors.SECRET, computer_id=computer_id)
    phone.request(VECTORS["pairing"]["offer"])
    phone.digits(VECTORS["pairing"]["reveal"])
    if case["error"] is None:
        phone.finish(VECTORS["pairing"]["result"], case["confirmed"])
    else:
        refused(case["error"], phone.finish, VECTORS["pairing"]["result"], case["confirmed"])


def test_vectors_hold_no_secret() -> None:
    """The files have no private or derived key. Only the codes hold the pairing secret."""
    text = json.dumps([VECTORS, SWIFT])
    keys = [value for name, value in vars(vectors).items() if name.endswith("_KEY")]
    assert len(keys) == 6
    values = [key.private_numbers().private_value.to_bytes(32, "big") for key in keys]
    values += [vectors.SECRET]
    values += [
        pairing.hkdf(vectors.SECRET, pairing.canonical("skynet-remote/pair/mac-key", role), 32)
        for role in ("computer", "phone")
    ]
    for value in values:
        assert value.hex() not in text
        assert pairing.to_base64(value) not in text


def test_changed_keys_or_name_change_the_digits() -> None:
    """Someone who knows the secret and changes a value gets other digits.

    Row: someone sees the pairing code and uses it first.
    """
    digits = {VECTORS["pairing"]["digits"]}
    changes: list[dict[str, Any]] = [
        {"name": "Other phone"},
        {"device_key": vectors.OTHER_KEY},
        {"command_key": vectors.OTHER_KEY},
        {"nonce": bytes(32)},
    ]
    for change in changes:
        pair = computer()
        digits.add(pair.receive_request(vectors.PhonePairing(vectors.SECRET, **change).request(pair.offer())).digits)
    assert len(digits) == 1 + len(changes)


def test_digits_keep_zeros_in_front(monkeypatch: pytest.MonkeyPatch) -> None:
    """The person always sees 6 digits.

    Args:
        monkeypatch: The pytest patcher.
    """
    monkeypatch.setattr(pairing, "hkdf", lambda *_: (3_000_042).to_bytes(8, "big"))
    assert pairing.digits_for(vectors.SECRET, b"") == "000042"


def test_older_side_is_named() -> None:
    """The error says which side to update."""
    assert pairing.choose_version((1, 2, 3), (2, 3, 4)) == 3
    refused("update_phone", pairing.choose_version, (2, 3), (1,))
    refused("update_computer", pairing.choose_version, (1,), (2, 3))
    refused("update_phone", pairing.choose_version, (1, 3), (2,))


def test_python_accepts_the_pairing_of_swift() -> None:
    """A request that Swift made pairs, with the same digits on both sides."""
    pair = computer()
    asked = pair.receive_request(SWIFT["request"])
    assert asked.phone_name == SWIFT["phone_name"]
    assert asked.digits == SWIFT["digits"]
    assert json.loads(asked.reveal) == json.loads(SWIFT["reveal"])
    stored, result = pair.allow()
    assert stored.phone_id == SWIFT["phone_id"]
    assert json.loads(result) == json.loads(SWIFT["result"])


@pytest.mark.parametrize("case", VECTORS["phone_names"], ids=lambda case: ascii(case["typed"]))
def test_names_that_swift_cleans_are_accepted(case: dict[str, str]) -> None:
    """The phone cleans a name, and the computer accepts exactly the clean form.

    Args:
        case: A typed name and its clean form.
    """
    if case["clean"]:
        assert pairing._read_phone_name(case["clean"]) == case["clean"]
    if case["typed"] != case["clean"]:
        refused("malformed", pairing._read_phone_name, case["typed"])
