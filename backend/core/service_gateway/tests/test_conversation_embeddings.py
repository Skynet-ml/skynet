"""Tests for the chat search embeddings: a chat text that did not change is not embedded again."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.config import settings
from core.service_gateway.embedding_pipeline import conversations
from core.storage.models import (
    EMBEDDING_DIM,
    AgentConversationModel,
    AgentMessageModel,
    Base,
    ConversationEmbeddingModel,
)

_START = datetime(2026, 1, 1, tzinfo=UTC)
_CHAT = "chat-1"


class _Embedder:
    """Embedder double that records each text and returns a new vector for each call."""

    def __init__(self) -> None:
        """Start with a working API and no calls."""
        self.texts: list[str] = []
        self.fails = False

    def available(self) -> bool:
        """Report the embedder as configured.

        Returns:
            Always True.
        """
        return True

    def encode(self, text: str, *, task: str | None = None, user: str | None = None) -> list[float] | None:
        """Record the text.

        Args:
            text: The text to embed.
            task: Ignored.
            user: Ignored.

        Returns:
            A vector that holds the number of the call, or None when the API fails.
        """
        self.texts.append(text)
        return None if self.fails else [float(len(self.texts))] * EMBEDDING_DIM


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> _Embedder:
    """Turn the embeddings on with a recording embedder.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The recording embedder.
    """
    fake = _Embedder()
    monkeypatch.setattr(settings, "embeddings_enabled", True)
    monkeypatch.setattr(settings, "embeddings_model", "model-1")
    monkeypatch.setattr(conversations, "get_embedder", lambda: fake)
    return fake


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Make a database that holds one chat with one turn.

    Yields:
        The engine of the database.
    """
    db = create_engine("sqlite://")
    names = ("agent_conversations", "agent_messages", "conversation_embeddings")
    Base.metadata.create_all(db, tables=[Base.metadata.tables[name] for name in names])
    with Session(db) as session:
        session.add(AgentConversationModel(id=_CHAT, username="ada", title="t", updated_at=_START))
        session.commit()
    _say(db, 0, "hello")
    yield db
    db.dispose()


def _say(engine: Engine, minute: int, content: str) -> None:
    """Store one message and move the chat's ``updated_at``, as a stored turn does.

    Args:
        engine: The test database.
        minute: Minutes after the start; it orders the messages.
        content: The message text.
    """
    at = _START + timedelta(minutes=minute)
    with Session(engine) as session:
        session.add(AgentMessageModel(conversation_id=_CHAT, role="user", content=content, created_at=at))
        session.execute(update(AgentConversationModel).values(updated_at=at))
        session.commit()


def _change_row(engine: Engine, **values: object) -> None:
    """Change the stored embedding row.

    Args:
        engine: The test database.
        **values: The columns to set.
    """
    with Session(engine) as session:
        session.execute(update(ConversationEmbeddingModel).values(**values))
        session.commit()


def _row(engine: Engine) -> tuple[str, str | None, float | None, datetime]:
    """Read the stored embedding row.

    Args:
        engine: The test database.

    Returns:
        The owner, the text, the first number of the vector and the embed time.
    """
    with Session(engine) as session:
        row = session.scalars(select(ConversationEmbeddingModel)).one()
        vector = row.embedding_summary
        return row.username, row.summary_text, None if vector is None else float(vector[0]), row.embedded_at


def test_a_reply_after_the_text_limit_makes_no_new_embedding(engine: Engine, embedder: _Embedder) -> None:
    """A long chat keeps its vector, takes the present owner and leaves the startup scan."""
    for minute in range(1, 8):
        _say(engine, minute, "x" * 1200)
    assert conversations.embed_conversation(_CHAT, engine=engine)
    _, text, vector, _ = _row(engine)
    _change_row(engine, embedded_at=_START, username="old-owner")
    _say(engine, 9, "a late message")
    assert conversations._fetch_stale_conversation_ids(engine) == [_CHAT]

    assert conversations.embed_conversation(_CHAT, engine=engine)

    assert len(embedder.texts) == 1
    assert _row(engine)[:3] == ("ada", text, vector)
    assert conversations._fetch_stale_conversation_ids(engine) == []


def test_changed_text_is_embedded_again(engine: Engine, embedder: _Embedder) -> None:
    """A new message in a short chat replaces the text and the vector."""
    assert conversations.embed_conversation(_CHAT, engine=engine)
    _say(engine, 1, "more")

    assert conversations.embed_conversation(_CHAT, engine=engine)

    assert embedder.texts == ["user: hello", "user: hello\nuser: more"]
    assert _row(engine)[:3] == ("ada", "model: model-1\nuser: hello\nuser: more", 2.0)


def test_a_row_without_a_vector_is_embedded_again(engine: Engine, embedder: _Embedder) -> None:
    """The same text does not hide a missing vector."""
    assert conversations.embed_conversation(_CHAT, engine=engine)
    _change_row(engine, embedding_summary=None)

    assert conversations.embed_conversation(_CHAT, engine=engine)

    assert _row(engine)[2] == 2.0


def test_a_failed_embedding_leaves_the_row_stale(engine: Engine, embedder: _Embedder) -> None:
    """A failed API call changes nothing, so the startup scan tries the chat again."""
    assert conversations.embed_conversation(_CHAT, engine=engine)
    _change_row(engine, embedded_at=_START)
    before = _row(engine)
    _say(engine, 1, "more")
    embedder.fails = True

    assert not conversations.embed_conversation(_CHAT, engine=engine)

    assert _row(engine) == before
    assert conversations._fetch_stale_conversation_ids(engine) == [_CHAT]


def test_a_model_change_embeds_the_same_text_again(
    engine: Engine, embedder: _Embedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vector of the old model does not stay, because the search query uses the new model."""
    assert conversations.embed_conversation(_CHAT, engine=engine)
    monkeypatch.setattr(settings, "embeddings_model", "model-2")

    assert conversations.embed_conversation(_CHAT, engine=engine)

    assert embedder.texts == ["user: hello", "user: hello"]
    assert _row(engine)[2] == 2.0


def test_a_parallel_embed_does_not_leave_its_text_with_another_vector(engine: Engine, embedder: _Embedder) -> None:
    """A slow embed of the old text, which writes last, cannot make the next embed trust its vector."""
    assert conversations.embed_conversation(_CHAT, engine=engine)
    _change_row(engine, embedding_summary=None)
    parallel: list[bool] = []

    @event.listens_for(engine, "before_cursor_execute")
    def write_first(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        """Run a complete embed of a newer text just before the slow embed writes its vector.

        Args:
            _conn: Ignored.
            _cursor: Ignored.
            statement: The SQL that is about to run.
            *_: Ignored.
        """
        if (
            not parallel
            and statement.startswith("UPDATE conversation_embeddings")
            and "embedding_summary=" in statement
        ):
            parallel.append(False)
            _say(engine, 1, "more")
            parallel[0] = conversations.embed_conversation(_CHAT, engine=engine)

    assert conversations.embed_conversation(_CHAT, engine=engine)
    assert parallel == [True]

    assert conversations.embed_conversation(_CHAT, engine=engine)

    _, text, vector, _ = _row(engine)
    assert text is not None
    assert text.endswith("user: hello\nuser: more")
    assert vector is not None
    assert embedder.texts[int(vector) - 1] == "user: hello\nuser: more"
