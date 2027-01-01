"""Tests of the store that holds the secrets of this Mac's CLI chats."""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import threading
import time
import traceback
from pathlib import Path

import pytest

from .. import chat_secrets
from ..chat_secrets import SECRET_TTL_SECONDS, ChatSecretError, ChatSecrets

VALUE = "test-SENTINEL-41c9"
OWNER = "ann"
CHAT = "chat-1"


@pytest.fixture
def store(tmp_path: Path) -> ChatSecrets:
    """Return a store on a temp folder.

    Args:
        tmp_path: The temp folder.

    Returns:
        The store.
    """
    return ChatSecrets(tmp_path / "state" / "chat-secrets")


def _saved(store: ChatSecrets, delivery: str, request_id: str | None = None) -> dict:
    """Open, answer and close one card.

    Args:
        store: The store.
        delivery: How the agent gets the value.
        request_id: The call's own id.

    Returns:
        What the agent reads.
    """
    store.open(OWNER, CHAT, "call-1", delivery=delivery, request_id=request_id)
    store.answer(OWNER, "call-1", {"value": VALUE})
    return store.close(OWNER, "call-1", "saved")


def _refused(call, *args, **kwargs) -> str:
    """Run a step that must fail.

    Args:
        call: The step.
        *args: Its arguments.
        **kwargs: Its named arguments.

    Returns:
        The reason code. The traceback must not hold the value.
    """
    with pytest.raises(ChatSecretError) as caught:
        call(*args, **kwargs)
    assert VALUE not in "".join(traceback.format_exception(caught.value))
    error: BaseException | None = caught.value
    while error is not None:
        assert VALUE not in repr(vars(error)) + repr(error)
        error = error.__cause__ or error.__context__
    return caught.value.reason


def test_a_reference_works_once(store: ChatSecrets) -> None:
    """The second use finds nothing."""
    ref = _saved(store, "secretRef")["secretRef"]
    assert store.consume(OWNER, CHAT, [ref]) == [VALUE]
    assert _refused(store.consume, OWNER, CHAT, [ref]) == "ref_unavailable"


def test_two_uses_at_once_give_one_value(store: ChatSecrets) -> None:
    """Only one of many threads gets the value."""
    ref = _saved(store, "secretRef")["secretRef"]
    got: list[str] = []

    def use() -> None:
        """Try to take the value."""
        with contextlib.suppress(ChatSecretError):
            got.extend(store.consume(OWNER, CHAT, [ref]))

    threads = [threading.Thread(target=use) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert got == [VALUE]


def test_another_chat_or_user_cannot_use_a_reference(store: ChatSecrets) -> None:
    """A wrong try gives nothing and does not use up the reference."""
    ref = _saved(store, "secretRef")["secretRef"]
    assert _refused(store.consume, OWNER, "chat-2", [ref]) == "ref_unavailable"
    assert _refused(store.consume, "bob", CHAT, [ref]) == "ref_unavailable"
    assert _refused(store.consume, OWNER, CHAT, [ref, "secret-ref:" + "0" * 32]) == "ref_unavailable"
    assert _refused(store.consume, OWNER, CHAT, [ref, ref]) == "ref_unavailable"
    assert _refused(store.consume, OWNER, CHAT, ["no ref"]) == "invalid_ref"
    assert store.consume(OWNER, CHAT, [ref]) == [VALUE]


def test_a_reference_ends_after_a_day(store: ChatSecrets, monkeypatch: pytest.MonkeyPatch) -> None:
    """An old value is gone, also from memory."""
    ref = _saved(store, "secretRef")["secretRef"]
    later = time.time() + SECRET_TTL_SECONDS + 1
    monkeypatch.setattr(chat_secrets.time, "time", lambda: later)
    assert _refused(store.consume, OWNER, CHAT, [ref]) == "ref_expired"
    assert store._stored == {}


def test_a_file_is_for_its_owner_only(store: ChatSecrets) -> None:
    """The folders are 0700, the file is 0600 under any umask, and no partial file stays."""
    before = os.umask(0)
    try:
        result = _saved(store, "file")
    finally:
        os.umask(before)
    path = Path(result["file"])
    assert path.read_text() == VALUE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert {stat.S_IMODE(folder.stat().st_mode) for folder in (path.parent, path.parent.parent)} == {0o700}
    assert [entry.name for entry in path.parent.iterdir()] == [path.name]
    assert VALUE not in str(result)
    assert "never print" in result["note"]


def test_a_card_with_fields_gives_one_file_each(store: ChatSecrets) -> None:
    """An optional field can stay empty; a missing or unknown one is refused."""
    store.open(OWNER, CHAT, "c", delivery="file", fields={"user": True, "password": True, "pin": False})
    assert _refused(store.answer, OWNER, "c", {"user": "ann"}) == "fields_mismatch"
    assert _refused(store.answer, OWNER, "c", {"user": "a", "password": VALUE, "x": VALUE}) == "fields_mismatch"
    store.answer(OWNER, "c", {"user": "ann", "password": VALUE, "pin": ""})
    files = store.close(OWNER, "c", "saved")["files"]
    assert {name: Path(path).read_text() for name, path in files.items()} == {"user": "ann", "password": VALUE}


def test_only_the_owner_answers_a_card_and_only_once(store: ChatSecrets) -> None:
    """Another user, a second answer and a closed card are refused."""
    store.open(OWNER, CHAT, "c", delivery="secretRef")
    assert _refused(store.answer, "bob", "c", {"value": VALUE}) == "not_found"
    store.answer(OWNER, "c", {"value": VALUE})
    assert _refused(store.answer, OWNER, "c", {"value": VALUE}) == "already_answered"
    store.close(OWNER, "c", "timed_out")
    assert _refused(store.answer, OWNER, "c", {"value": VALUE}) == "not_found"


@pytest.mark.parametrize("outcome", ["declined", "cancelled", "timed_out"])
def test_a_card_that_ends_without_an_approval_keeps_nothing(store: ChatSecrets, outcome: str) -> None:
    """A typed value goes away with its card."""
    store.open(OWNER, CHAT, "c", delivery="file")
    store.answer(OWNER, "c", {"value": VALUE})
    assert store.close(OWNER, "c", outcome)["status"] == outcome
    assert VALUE not in repr(vars(store))
    assert not store._cards
    assert not store._stored
    assert not store._root.exists()


def test_an_approval_with_no_value_is_not_saved(store: ChatSecrets) -> None:
    """An approval from outside the card gives the agent nothing."""
    store.open(OWNER, CHAT, "c", delivery="secretRef")
    assert store.close(OWNER, "c", "saved")["status"] == "declined"


def test_a_retry_with_the_same_id_gets_the_first_result(store: ChatSecrets) -> None:
    """No second card shows, and another chat's id is another call."""
    store.open(OWNER, CHAT, "c", delivery="file", request_id="r")
    assert _refused(store.earlier_result, OWNER, CHAT, "r") == "already_open"
    store.close(OWNER, "c", "declined")
    first = store.earlier_result(OWNER, CHAT, "r")
    assert first is not None
    assert first["status"] == "declined"
    assert store.earlier_result(OWNER, "chat-2", "r") is None
    assert store.earlier_result(OWNER, CHAT, None) is None


def test_a_deleted_chat_leaves_nothing(store: ChatSecrets) -> None:
    """Its cards, references and files go; another chat keeps its own."""
    file = Path(_saved(store, "file")["file"])
    ref = _saved(store, "secretRef", "r")["secretRef"]
    other = store._write("chat-2", VALUE)
    store.open(OWNER, CHAT, "c", delivery="secretRef")
    store.forget_chat(CHAT)
    assert not file.exists()
    assert not file.parent.exists()
    assert other.exists()
    assert _refused(store.consume, OWNER, CHAT, [ref]) == "ref_unavailable"
    assert _refused(store.answer, OWNER, "c", {"value": VALUE}) == "not_found"
    assert store.earlier_result(OWNER, CHAT, "r") is None


def test_the_start_sweep_deletes_old_files_only(store: ChatSecrets) -> None:
    """A new process deletes the files of an earlier one, a half-written file too."""
    old, new = store._write(CHAT, VALUE), store._write(CHAT, VALUE)
    lone = store._write("chat-2", VALUE)
    partial = old.with_name("a" * 32 + ".partial")
    partial.write_text(VALUE)
    foreign = old.with_name("notes.txt")
    foreign.write_text("x")
    past = time.time() - SECRET_TTL_SECONDS - 1
    for path in (old, partial, foreign, lone):
        os.utime(path, (past, past))
    ChatSecrets(store._root).sweep_hourly()
    assert not old.exists()
    assert not partial.exists()
    assert not lone.parent.exists()
    assert new.exists()
    assert foreign.exists()


def test_a_failed_write_names_no_value(
    store: ChatSecrets, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither the error, its chain nor the log holds the value, and no file stays."""
    caplog.set_level(logging.DEBUG)
    assert _refused(store._write, CHAT, VALUE + "\ud800") == "store_failed"
    first = store._write

    def fail_second(conversation_id: str, value: str) -> Path:
        """Write the first file and refuse the next.

        Args:
            conversation_id: The chat.
            value: The value.

        Returns:
            The first file.
        """
        monkeypatch.setattr(store, "_write", lambda *_: first(CHAT, "\ud800"))
        return first(conversation_id, value)

    monkeypatch.setattr(store, "_write", fail_second)
    store.open(OWNER, CHAT, "c", delivery="file", fields={"a": True, "b": True})
    store.answer(OWNER, "c", {"a": VALUE, "b": VALUE})
    assert _refused(store.close, OWNER, "c", "saved") == "store_failed"
    assert list(store._root.glob("*/*")) == []
    assert VALUE not in caplog.text
