"""Test steering request validation, withdrawal responses, and pending caps."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ...service_gateway.agents.cli_turn import typed_text
from ...service_gateway.agents.model_text import mark_model_text
from ...service_gateway.agents.steering import SteerStore
from ..routers import generalist_agent as agent_mod
from ..routers.generalist_agent import GeneralistAgentRequest, SteerWithdrawResponse
from .conftest import bypass_auth


@pytest.mark.parametrize("model", [GeneralistAgentRequest])
def test_turn_steer_key_rejects_empty(model: type) -> None:
    """Reject an explicitly empty key without making omitted keys mandatory.

    Args:
        model: An agent turn request model.
    """
    field = model.model_fields["steer_key"]
    assert not field.is_required()
    with pytest.raises(ValidationError) as error:
        model.model_validate({"steer_key": "", "user_message": "hello"})
    assert any(item["loc"] == ("steer_key",) for item in error.value.errors())


def test_delivered_field_has_schema_description() -> None:
    """Describe delivered ids without changing the existing class description."""
    schema = SteerWithdrawResponse.model_json_schema()
    assert schema["description"] == "Messages returned to the client, oldest first."
    assert schema["properties"]["delivered"].get("description")


def test_withdraw_response_shape_and_omitted_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return withdrawn and delivered ids for the authenticated caller's full key.

    Args:
        monkeypatch: Replace the shared store with an isolated fallback store.
    """
    store = SteerStore()
    monkeypatch.setattr(agent_mod, "get_steer_store", lambda: store)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    client = TestClient(app)
    delivered = store.post("alice", "turn", "read")
    store.mark_delivered("alice", "turn", store.take("alice", "turn"))
    unread = store.post("alice", "turn", "unread")
    foreign = store.post("mallory", "turn", "private")
    response = client.post("/optimizations/agent-steer/withdraw", json={"steer_key": "turn"})
    assert response.status_code == 200
    assert response.json() == {"ids": [unread], "delivered": [delivered]}
    assert store.take("mallory", "turn") == [(foreign, "private")]


def test_over_cap_post_is_rejected_without_losing_pending_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject an eleventh pending steer so the client can queue it instead.

    Args:
        monkeypatch: Replace the shared store with an isolated fallback store.
    """
    store = SteerStore()
    monkeypatch.setattr(agent_mod, "get_steer_store", lambda: store)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    client = TestClient(app)
    for index in range(10):
        assert (
            client.post("/optimizations/agent-steer", json={"steer_key": "turn", "text": str(index)}).status_code == 200
        )
    response = client.post("/optimizations/agent-steer", json={"steer_key": "turn", "text": "queue me"})
    assert response.status_code == 429
    assert len(store.take("alice", "turn")) == 10


def test_a_steer_marks_the_text_that_the_user_did_not_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn gets the same marks for a steer as for a sent message, from the places that the app sends.

    Args:
        monkeypatch: Replace the shared store with an isolated fallback store.
    """
    store = SteerStore()
    monkeypatch.setattr(agent_mod, "get_steer_store", lambda: store)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    body = {"steer_key": "turn", "text": "😀 $deploy\nmine", "model_parts": [[2, 9]]}
    assert TestClient(app).post("/optimizations/agent-steer", json=body).status_code == 200
    [(_, text)] = store.take("alice", "turn")
    assert text == "😀 \u2063$deploy\u2064\nmine"


@pytest.mark.parametrize(
    ("sent", "parts", "text"),
    [
        ("a\x00b $go", [[4, 7]], "ab \u2063$go\u2064"),
        ("a\ud83d $go", [[3, 6]], "a? \u2063$go\u2064"),
        ("😀 $go", [[2, 5]], "😀 \u2063$go\u2064"),
    ],
    ids=["nul", "half", "good"],
)
def test_a_steer_reaches_the_turn_as_text_that_can_be_stored(
    monkeypatch: pytest.MonkeyPatch, sent: str, parts: list[list[int]], text: str
) -> None:
    """The turn reads the text that the chat stores, and the marks stay on their words (SM-g-2)."""
    store = SteerStore()
    monkeypatch.setattr(agent_mod, "get_steer_store", lambda: store)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    body = json.dumps({"steer_key": "turn", "text": sent, "model_parts": parts})
    headers = {"Content-Type": "application/json"}
    assert TestClient(app).post("/optimizations/agent-steer", content=body, headers=headers).status_code == 200
    assert [message for _, message in store.take("alice", "turn")] == [text]


def test_a_steer_that_is_empty_when_clean_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A steer of NULs only is an empty steer."""
    monkeypatch.setattr(agent_mod, "get_steer_store", SteerStore)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    response = TestClient(app).post("/optimizations/agent-steer", json={"steer_key": "turn", "text": "\x00"})
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("text", "parts", "clean", "moved"),
    [
        ("\x00a\x00b", [[1, 2], [3, 4]], "ab", [(0, 1), (1, 2)]),
        # The two halves of one character, as a caller in this process can send them.
        ("\ud83d\ude00 ab", [[3, 5]], "😀 ab", [(2, 4)]),
        ("\ude00\ud83d ab", [[3, 5]], "?? ab", [(3, 5)]),
        ("שלום 😀 ab", [[7, 9]], "שלום 😀 ab", [(7, 9)]),
    ],
    ids=["nul", "pair", "halves", "good"],
)
def test_the_marked_places_move_with_the_clean_text(
    text: str, parts: list[list[int]], clean: str, moved: list[tuple[int, int]]
) -> None:
    """Each place still names the same words after the text loses or joins characters."""
    turn = agent_mod.ChatTurn(role="user", content=text, model_parts=cast(Any, parts))
    assert (turn.content, [tuple(part) for part in turn.model_parts or []]) == (clean, moved)


def test_a_scheduled_and_a_compact_request_hold_clean_text() -> None:
    """A schedule builds its request in this process, and a compact request reads two texts."""
    turn = agent_mod.GeneralistAgentRequest(user_message="go\x00", wizard_state={}, trust_mode="auto")
    assert turn.user_message == "go"
    compact = agent_mod.CompactChatRequest.model_validate(
        {"chat_history": [], "instructions": "keep\x00", "compaction_summary": "old\ud83d"}
    )
    assert (compact.instructions, compact.compaction_summary) == ("keep", "old?")


def test_a_removed_character_does_not_change_which_skill_name_the_user_wrote() -> None:
    """The first name is the user's and the second is a model's, also after the text loses a NUL."""
    turn = agent_mod.GeneralistAgentRequest(
        user_message="\x00 $go $no", wizard_state={}, trust_mode="auto", model_parts=[(6, 9)]
    )
    assert typed_text(mark_model_text(turn.user_message, turn.model_parts)) == " $go  no"
