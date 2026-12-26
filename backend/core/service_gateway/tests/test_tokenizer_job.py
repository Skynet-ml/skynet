"""The job that gets the tokenizers of new open models, with a fake Hugging Face and no network (SKY-1456, SKY-1458)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import tempfile
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session
from tokenizers import Tokenizer

from core.billing.openrouter_prices import MODELS_URL
from core.config import app_env
from core.service_gateway.agents import generalist, stored_tokenizers, token_count, tokenizer_job, tokenizer_process
from core.service_gateway.agents.open_tokenizers import packed_source, source_for
from core.service_gateway.agents.tokenizer_check import from_tekken
from core.storage.models import Base, StoredTokenizerModel, TokenCountCheckModel
from core.storage.object_store import LocalObjectStore

_NOW = datetime(2026, 12, 1, tzinfo=UTC)
_COMMIT = "a" * 40
_TOKEN = "test-login"
_TEXT = "hello hello, שלום\n" * 40
_TABLES = [Base.metadata.tables[name] for name in ("stored_tokenizers", "token_count_checks")]
_TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""


def _letters() -> dict[int, str]:
    """Give the letter that stands for each byte in a byte-level vocabulary.

    Returns:
        The letters.
    """
    visible = [*range(33, 127), *range(161, 173), *range(174, 256)]
    hidden = [byte for byte in range(256) if byte not in visible]
    return {byte: chr(byte) for byte in visible} | {byte: chr(256 + index) for index, byte in enumerate(hidden)}


def _tokenizer(**changes: Any) -> bytes:
    """Write a small ``tokenizer.json`` that can read every text.

    Args:
        **changes: Other values for its top level.

    Returns:
        The file.
    """
    tokens = [*_letters().values(), "he", "ll", "hell", "hello"]
    content = {
        "version": "1.0",
        "added_tokens": [],
        "pre_tokenizer": {"type": "ByteLevel", "add_prefix_space": False, "trim_offsets": True, "use_regex": True},
        "model": {
            "type": "BPE",
            "vocab": {token: index for index, token in enumerate(tokens)},
            "merges": [["h", "e"], ["l", "l"], ["he", "ll"], ["hell", "o"]],
        },
    }
    return json.dumps(content | changes).encode()


def _count(content: bytes, value: str = _TEXT) -> int:
    """Count a text with the library itself, as the reference.

    Args:
        content: The ``tokenizer.json``.
        value: The text.

    Returns:
        The tokens.
    """
    tokenizer = Tokenizer.from_str(content.decode())
    tokenizer.no_truncation()
    return len(tokenizer.encode(value, add_special_tokens=False).ids)


def _streamed(content: bytes) -> httpx.Response:
    """Answer with bytes that the client reads step by step, as from a real site.

    Args:
        content: The bytes.

    Returns:
        The answer.
    """
    return httpx.Response(200, content=(content[at : at + (1 << 20)] for at in range(0, len(content), 1 << 20)))


class _Site:
    """OpenRouter's list and Hugging Face, in memory."""

    def __init__(self) -> None:
        """Start with no model."""
        self.models: list[dict[str, Any]] = []
        self.repos: dict[str, dict[str, Any]] = {}
        self.requests: list[httpx.Request] = []

    def add(self, model: str, repo: str, files: dict[str, bytes] | None = None, **options: Any) -> None:
        """Add a model and its repository.

        Args:
            model: The name on OpenRouter.
            repo: The repository on Hugging Face.
            files: Its files. The default is one good tokenizer.
            **options: ``license``, ``gated``, ``status`` (of an anonymous request) and ``login_status``.
        """
        self.models.append({"id": model, "hugging_face_id": repo})
        self.repos[repo] = {"files": {"tokenizer.json": _tokenizer()} if files is None else files, **options}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        self.requests.append(request)
        if str(request.url) == MODELS_URL:
            return httpx.Response(200, json={"data": self.models})
        path = request.url.path
        if request.url.host != "huggingface.co":
            repo, _, name = path.strip("/").partition("/files/")
            return _streamed(self.repos[repo]["files"][name])
        owner, name = path.removeprefix("/api/models").strip("/").split("/")[:2]
        repo = self.repos[f"{owner}/{name}"]
        login = request.headers.get("authorization")
        status = repo.get("login_status", 200) if login else repo.get("status", 200)
        if path.startswith("/api/"):
            if status != 200:
                return httpx.Response(status)
            info = {"sha": repo.get("commit", _COMMIT), "gated": repo.get("gated", False)}
            info["cardData"] = {"license": repo["license"]} if "license" in repo else None
            info["siblings"] = [{"rfilename": file} for file in (*repo["files"], *repo.get("listed", ()))]
            return _streamed(json.dumps(info).encode())
        file = path.rsplit("/", 1)[-1]
        if repo.get("gated") and not login:
            return httpx.Response(401)
        if status != 200 or file not in repo["files"]:
            return httpx.Response(status if status != 200 else 404)
        return httpx.Response(302, headers={"location": f"https://cdn.hf.co/{owner}/{name}/files/{file}?signed=1"})

    def paths(self, part: str) -> list[str]:
        """List the requests whose path has a text.

        Args:
            part: The text.

        Returns:
            The paths.
        """
        return [request.url.path for request in self.requests if part in request.url.path]


@pytest.fixture(autouse=True)
def _own_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test its own memory, disk and helper process."""
    folder = tmp_path / "tmp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setenv("TMPDIR", str(folder))
    for name, empty in (("_ready", {}), ("_distrusted", frozenset()), ("_catalog", frozenset())):
        monkeypatch.setattr(stored_tokenizers, name, empty)
    monkeypatch.setattr(stored_tokenizers, "_hidden", {})
    monkeypatch.setattr(stored_tokenizers, "_notes", {})
    monkeypatch.setattr(tokenizer_job, "_verified", set())
    helper = tokenizer_process.TokenizerProcess()
    monkeypatch.setattr(token_count, "tokenizer_process", helper)
    yield
    if helper._process is not None:
        helper._process.kill()


@pytest.fixture
def site() -> _Site:
    """Give the fake sites.

    Returns:
        The sites.
    """
    return _Site()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Make the two tables.

    Yields:
        The engine.
    """
    made = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    Base.metadata.create_all(made, tables=_TABLES)
    yield made
    made.dispose()


@pytest.fixture
def store(tmp_path: Path) -> LocalObjectStore:
    """Give an empty object store.

    Returns:
        The store.
    """
    return LocalObjectStore(tmp_path / "store")


def _run(engine: Engine, store: LocalObjectStore, site: _Site, token: str | None = None, now: datetime = _NOW) -> bool:
    """Run one pass and bring the memory up to date.

    Args:
        engine: The database.
        store: The object store.
        site: The sites.
        token: The login.
        now: The time.

    Returns:
        Whether the pass came to its end.
    """
    with httpx.Client(transport=httpx.MockTransport(site)) as client:
        names, repos = tokenizer_job.read_catalog(client)
        stored_tokenizers.set_catalog(names)
        done = tokenizer_job.run_pass(engine, store, client, repos, now, token)
    tokenizer_job.refresh(engine, store)
    return done


def _row(engine: Engine, model: str) -> StoredTokenizerModel:
    """Read the row of a model.

    Args:
        engine: The database.
        model: The name.

    Returns:
        The row.
    """
    with Session(engine, expire_on_commit=False) as session:
        row = session.get(StoredTokenizerModel, model)
    assert row is not None
    return row


def test_a_new_open_model_counts_with_its_own_tokenizer(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """After one pass, the real helper process counts with the model's file, for each route of the model only."""
    # The published file cuts each text to four tokens, and a count must not.
    cut = {"direction": "Right", "max_length": 4, "strategy": "LongestFirst", "stride": 0}
    content = _tokenizer(truncation=cut)
    site.add("maker/new-1", "Maker/New-1", {"tokenizer.json": content, "tokenizer_config.json": b"{}"}, license="mit")
    assert token_count.split_name("openrouter/maker/new-1", None).startswith("o200k_base")
    assert _run(engine, store, site)

    source = source_for("openrouter/maker/new-1:free")
    assert source == ("stored", hashlib.sha256(content).hexdigest(), "Maker/New-1")
    assert token_count.exact_tokenizer("openrouter/maker/new-1", source)
    assert token_count.count_parts("openrouter/maker/new-1", [[_TEXT]], 60, source=source) == [_count(content)]
    assert source_for("maker/new-1-plus") is None
    assert source_for("other/new-1") is None
    row = _row(engine, "maker/new-1")
    assert (row.state, row.commit, row.license, row.size_bytes) == ("ready", _COMMIT, "mit", len(content))


def test_the_license_is_stored_and_does_not_decide(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """A custom license, and none at all, give a tokenizer too."""
    site.add("maker/custom", "Maker/Custom", license="other")
    site.add("maker/silent", "Maker/Silent")
    _run(engine, store, site)
    rows = [_row(engine, name) for name in ("maker/custom", "maker/silent")]
    assert [(row.state, row.license) for row in rows] == [("ready", "other"), ("ready", None)]


def test_a_packed_tokenizer_wins(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """The job does not ask for a model of this package, and a row for one has no effect on it."""
    model = "z-ai/glm-5"
    site.add(model, "zai-org/GLM-5")
    with Session(engine) as session, session.begin():
        session.add(StoredTokenizerModel(model=model, repo="x/y", state="skipped", reason="no_file", checked_at=_NOW))
    _run(engine, store, site)
    assert site.paths("GLM-5") == []
    assert source_for(model) == packed_source(model) is not None
    assert stored_tokenizers.hidden_models() == {}


def test_a_ready_tokenizer_never_changes(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """A later push to the repository starts no download."""
    site.add("maker/new-1", "Maker/New-1")
    _run(engine, store, site)
    before, asked = _row(engine, "maker/new-1").sha256, len(site.paths("New-1"))
    site.repos["Maker/New-1"] |= {"commit": "b" * 40, "files": {"tokenizer.json": _tokenizer(version="2.0")}}
    _run(engine, store, site, now=_NOW + timedelta(days=30))
    assert len(site.paths("New-1")) == asked
    assert _row(engine, "maker/new-1").sha256 == before


_LONELY = json.dumps({"added_tokens_decoder": {"9": {"content": "<|end|>"}}}).encode()


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"tokenizer.json": b" " * ((50 << 20) + 1)}, "too_large"),
        ({"tokenizer.json": b"{"}, "bad_format"),
        ({"tokenizer.json": _tokenizer(normalizer={"type": "Lowercase"})}, "bad_format"),
        ({"tokenizer.json": _tokenizer(), "tokenizer_config.json": _LONELY}, "bad_format"),
    ],
    ids=["too large", "broken", "unknown part", "missing control token"],
)
def test_a_bad_file_is_refused_and_the_pass_goes_on(
    engine: Engine, store: LocalObjectStore, site: _Site, files: dict[str, bytes], reason: str
) -> None:
    """A file that is not fit for use gives its reason, hides nothing, and the next model still gets its own."""
    site.add("maker/bad", "Maker/Bad", files)
    site.add("maker/good", "Maker/Good")
    assert _run(engine, store, site)
    assert (_row(engine, "maker/bad").state, _row(engine, "maker/bad").reason) == ("skipped", reason)
    assert source_for("maker/bad") is None
    assert source_for("maker/good") is not None
    assert stored_tokenizers.hidden_models() == {}


def test_a_pattern_that_never_ends_is_too_heavy(
    engine: Engine, store: LocalObjectStore, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limited process ends such a file, not the server."""
    monkeypatch.setattr(tokenizer_job, "_CHECK_SECONDS", 3.0)
    split = {"type": "Split", "pattern": {"Regex": "a*(?=[^a])"}, "behavior": "Isolated", "invert": False}
    level = {"type": "ByteLevel", "add_prefix_space": False, "trim_offsets": True, "use_regex": False}
    slow = _tokenizer(pre_tokenizer={"type": "Sequence", "pretokenizers": [split, level]})
    site.add("maker/slow", "Maker/Slow", {"tokenizer.json": slow})
    _run(engine, store, site)
    assert _row(engine, "maker/slow").reason == "too_heavy"


def test_a_tekken_file_counts_like_the_vendors_tokens(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """A repository with only ``tekken.json`` gives a tokenizer that reads the file's own tokens."""
    words = [bytes([byte]) for byte in range(256)] + [b"he", b"ll", b"hell", b"hello"]
    vocab = [{"rank": rank, "token_bytes": base64.b64encode(word).decode()} for rank, word in enumerate(words)]
    # The last token is outside the size that the file names, so the model does not have it.
    vocab.append({"rank": len(words), "token_bytes": base64.b64encode(b"hello,").decode()})
    size = {"default_vocab_size": len(words) + 10, "default_num_special_tokens": 10}
    tekken = {"config": {"pattern": r"[^\s]+|\s+", **size}, "vocab": vocab}
    site.add("maker/tekken", "Maker/Tekken", {"tekken.json": json.dumps(tekken).encode()})
    _run(engine, store, site)
    source = source_for("maker/tekken")
    assert source is not None
    # "hello" is one token and "," is another; the space and each byte of the two Hebrew letters stay alone.
    assert token_count.count_parts("maker/tekken", [["hello, של"]], 60, source=source) == [7]
    assert _count(json.dumps(from_tekken(tekken)).encode(), "hello, של") == 7


def test_other_bytes_in_the_store_are_not_used(
    engine: Engine, store: LocalObjectStore, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server compares the file with its digest before it counts with it."""
    site.add("maker/new-1", "Maker/New-1")
    _run(engine, store, site)
    sha256 = _row(engine, "maker/new-1").sha256
    assert sha256 is not None
    # Another server, whose disk is empty.
    stored_tokenizers.file_path(sha256).unlink()
    monkeypatch.setattr(tokenizer_job, "_verified", set())
    store.delete(f"tokenizers/{sha256}.json")
    store.put(f"tokenizers/{sha256}.json", _tokenizer(version="2.0"))
    tokenizer_job.refresh(engine, store)
    assert source_for("maker/new-1") is None
    assert not stored_tokenizers.file_path(sha256).exists()


def test_a_gated_repository_needs_the_login(
    engine: Engine, store: LocalObjectStore, site: _Site, caplog: pytest.LogCaptureFixture
) -> None:
    """No login or a refused one is ``gated``. Access that comes later works in the next day's pass."""
    caplog.set_level(logging.DEBUG)
    site.add("maker/gated", "Maker/Gated", gated="manual", login_status=403)
    site.add("maker/open", "Maker/Open")
    _run(engine, store, site)
    assert _row(engine, "maker/gated").reason == "gated"
    assert site.paths("Gated/resolve") == []

    # The info of a gated repository is public, and only its files are refused.
    _run(engine, store, site, _TOKEN, _NOW + timedelta(days=1))
    assert _row(engine, "maker/gated").reason == "gated"
    assert stored_tokenizers.hidden_models() == {}

    site.repos["Maker/Gated"]["login_status"] = 200
    _run(engine, store, site, _TOKEN, _NOW + timedelta(days=2))
    assert _row(engine, "maker/gated").state == "ready"

    with_login = [request.url for request in site.requests if "authorization" in request.headers]
    assert with_login
    assert {url.host for url in with_login} == {"huggingface.co"}
    assert all("/Maker/Gated/" in url.path for url in with_login)
    assert any(request.url.host == "cdn.hf.co" for request in site.requests)
    assert _TOKEN not in caplog.text
    with engine.connect() as connection:
        rows = [str(tuple(row)) for table in _TABLES for row in connection.execute(select(table))]
    assert not any(_TOKEN in row for row in rows)


def test_a_pause_of_the_site_ends_the_pass(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """After 429 the pass asks nothing more and says that models are left."""
    site.add("maker/a", "Maker/A", status=429)
    site.add("maker/b", "Maker/B")
    assert not _run(engine, store, site)
    assert site.paths("Maker/B") == []


def test_only_a_repository_with_no_usable_file_hides_its_model(
    engine: Engine, store: LocalObjectStore, site: _Site
) -> None:
    """Every other answer can change without the model's maker, so the model stays in the list."""
    site.add("maker/gguf", "Maker/GGUF", {"model.gguf": b"x"})
    site.add("maker/gone", "Maker/Gone", status=404)
    site.add("maker/private", "Maker/Private", status=401, login_status=404)
    site.add("maker/old-login", "Maker/Old-Login", status=401, login_status=401)
    site.add("maker/down", "Maker/Down", status=503)
    site.add("maker/lost-file", "Maker/Lost-File", {}, listed=["tokenizer.json"])
    site.add("maker/odd", "../odd")
    site.add("maker/gated", "Maker/Gated", gated="auto")

    _run(engine, store, site)
    # Without a login, 401 does not tell a private repository from a missing one.
    assert stored_tokenizers.hidden_models() == {"maker/gguf": "Maker/GGUF", "maker/gone": "Maker/Gone"}
    assert _row(engine, "maker/private").reason == "no_access"
    assert _row(engine, "maker/lost-file").reason == "http"

    _run(engine, store, site, _TOKEN, _NOW + timedelta(days=1))
    assert set(stored_tokenizers.hidden_models()) == {"maker/gguf", "maker/gone", "maker/private"}


def test_a_private_repository_that_the_login_reads_is_ready(
    engine: Engine, store: LocalObjectStore, site: _Site
) -> None:
    """The login reads the info and the file."""
    site.add("maker/private", "Maker/Private", status=401)
    _run(engine, store, site, _TOKEN)
    assert _row(engine, "maker/private").state == "ready"


def test_a_hidden_model_comes_back_and_a_failed_read_changes_nothing(
    engine: Engine, store: LocalObjectStore, site: _Site
) -> None:
    """The next look at the repository finds the new file."""
    site.add("maker/late", "Maker/Late", {"model.gguf": b"x"})
    _run(engine, store, site)
    hidden = dict(stored_tokenizers.hidden_models())
    assert hidden == {"maker/late": "Maker/Late"}

    broken = create_engine("sqlite://")
    job = tokenizer_job.TokenizerJob(broken, store, httpx.MockTransport(lambda _request: httpx.Response(503)))
    job.tick()
    assert stored_tokenizers.hidden_models() == hidden

    site.repos["Maker/Late"]["files"] = {"tokenizer.json": _tokenizer()}
    _run(engine, store, site, now=_NOW + timedelta(days=7))
    assert stored_tokenizers.hidden_models() == {}
    assert source_for("maker/late") is not None


@pytest.mark.parametrize(
    ("grown", "counts", "added", "gap"),
    [
        (10_000, (0, 10_000, 0, 0), 0, 0.0),
        # The marks around two messages are inside the range.
        (10_050, (0, 10_000, 0, 0), 2, 0.0),
        (10_000, (0, 9_000, 0, 0), 0, 0.1),
        (10_000, (500, 11_500, 0, 0), 0, 0.1),
        # Reasoning that the template can drop makes the range too wide to tell.
        (10_000, (0, 10_000, 0, 5_000), 0, None),
        # Outside even that wide range, on each side, the count is wrong.
        (10_000, (0, 12_000, 0, 5_000), 0, 0.2),
        (10_000, (0, 4_000, 0, 5_000), 0, 0.1),
    ],
)
def test_the_gap_is_what_lies_outside_the_possible_growth(
    grown: int, counts: tuple[int, ...], added: int, gap: float | None
) -> None:
    """Only a growth that the messages cannot explain counts against the tokenizer."""
    assert generalist.growth_gap(grown, counts, added) == (None if gap is None else pytest.approx(gap))


@pytest.mark.parametrize(
    ("block", "compared"),
    [
        ({"type": "reasoning.text", "text": "thinking"}, True),
        ({"type": "reasoning.summary", "summary": "thinking"}, True),
        ({"type": "reasoning.encrypted", "data": "opaque"}, False),
    ],
)
def test_a_growth_with_encrypted_reasoning_is_not_compared(block: dict[str, str], compared: bool) -> None:
    """The provider counts the encrypted reasoning, so its growth says nothing about the tokenizer."""
    summary = {"type": "reasoning.summary", "summary": "short"}
    asked = {"role": "user", "content": "go"}
    answer = {"role": "assistant", "content": "ok", "reasoning_details": [summary, block]}
    first = {"provider": "Host", "messages": [asked], "usage": {"prompt_tokens": 1_000}}
    last = {"provider": "Host", "messages": [asked, answer], "usage": {"prompt_tokens": 9_000}}
    assert (generalist._growth_parts(first, last) is not None) == compared


@pytest.mark.parametrize(("share", "bad"), [(1.0, False), (0.7, True), (1.6, True)])
def test_a_turn_with_reasoning_and_many_tool_calls_reports_only_a_wrong_count(share: float, bad: bool) -> None:
    """The template writes each call id twice, and that is no fault of the tokenizer."""
    model = "openrouter/openai/gpt-6-astra"
    source = source_for(model)
    ids = [f"call_{hashlib.sha256(bytes([n])).hexdigest()[:24]}" for n in range(40)]
    calls = [{"id": one, "function": {"name": "run", "arguments": '{"code": "x"}'}} for one in ids]
    asked = {"role": "user", "content": "go"}
    thinking = "I read the file and then I run the code. " * 60
    answer = {"role": "assistant", "content": "", "reasoning_content": thinking, "tool_calls": calls}
    results = [{"role": "tool", "tool_call_id": one, "content": "one line of output " * 40} for one in ids]
    texts = [thinking, *ids, *ids]
    texts += [text for call in calls for text in call["function"].values()]
    texts += [result["content"] for result in results]
    marks = 10 * (1 + len(results))
    grown = sum(token_count.count_parts(model, [[text] for text in texts], 60, source=source)) + marks
    first = {"provider": "Host", "messages": [asked], "usage": {"prompt_tokens": 1_000}}
    usage = {"prompt_tokens": 1_000 + round(grown * share)}
    last = {"provider": "Host", "messages": [asked, answer, *results], "usage": usage}
    gaps: list[float | None] = []
    generalist.turn_context_usage(
        [first, last],
        model=model,
        connector_names=set(),
        skill_names=[],
        skill_texts=[],
        window=200_000,
        max_output=8_192,
        previous=None,
        on_count=lambda _tokenizer, gap: gaps.append(gap),
    )
    assert len(gaps) == 1
    assert ((gaps[0] or 0) > stored_tokenizers.MAX_GAP) == bad


def test_a_tokenizer_that_misses_the_vendors_count_loses_its_place(
    engine: Engine, store: LocalObjectStore, site: _Site
) -> None:
    """The third bad check makes the rows an estimate, with a new name for the split, and hides nothing."""
    site.add("maker/new-1", "Maker/New-1")
    _run(engine, store, site)
    model = "openrouter/maker/new-1"
    source = source_for(model)
    trusted = token_count.split_name(model, source)
    for bad in (1, 2, 3):
        stored_tokenizers.note_turn(model, "tokenizer", token_count.counter_name(model, source), 0.2)
        tokenizer_job.flush_notes(engine)
        tokenizer_job.refresh(engine, store)
        assert token_count.exact_tokenizer(model, source_for(model)) == (bad < 3)
        assert (token_count.split_name(model, source_for(model)) == trusted) == (bad < 3)
    assert stored_tokenizers.hidden_models() == {}


def test_a_name_outside_the_public_list_is_never_stored(engine: Engine, store: LocalObjectStore, site: _Site) -> None:
    """The name of a user's own model can be private."""
    site.add("maker/new-1", "Maker/New-1")
    _run(engine, store, site)
    stored_tokenizers.note_turn("openai/my-secret-tune", "estimate", "o200k_base", None)
    stored_tokenizers.note_turn("openrouter/maker/new-1", "tokenizer", "stored:x", None)
    tokenizer_job.flush_notes(engine)
    with Session(engine) as session:
        assert list(session.scalars(select(TokenCountCheckModel.model))) == ["maker/new-1"]


def test_one_alert_names_the_used_models_with_no_exact_count(
    engine: Engine, store: LocalObjectStore, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The alert gives the reason, comes once in 30 days, and leaves out a hidden model."""
    alerts: list[str] = []
    monkeypatch.setattr(tokenizer_job, "send_alert", lambda _title, body, level: alerts.append(body))
    site.add("maker/bad", "Maker/Bad", {"tokenizer.json": b"{"})
    site.add("maker/gguf", "Maker/GGUF", {"model.gguf": b"x"})
    _run(engine, store, site)
    for model in ("maker/bad", "maker/gguf"):
        for _ in range(5):
            stored_tokenizers.note_turn(model, "estimate", token_count.counter_name(model, None), None)
    tokenizer_job.flush_notes(engine)
    now = datetime.now(UTC)
    tokenizer_job.warn(engine, now)
    tokenizer_job.warn(engine, now + timedelta(days=1))
    assert len(alerts) == 1
    assert "maker/bad: estimate" in alerts[0]
    assert "bad_format" in alerts[0]
    assert "gguf" not in alerts[0]


def test_the_alert_tells_how_many_turns_the_vendor_counted(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A few estimates beside many vendor counts look different from a model with no count at all."""
    alerts: list[str] = []
    monkeypatch.setattr(tokenizer_job, "send_alert", lambda _title, body, level: alerts.append(body))
    now = datetime.now(UTC)
    model = "anthropic/claude-new"
    counter = token_count.counter_name(model, None)
    with Session(engine) as session, session.begin():
        for method, turns in (("vendor", 995), ("estimate", 5)):
            session.add(
                TokenCountCheckModel(
                    model=model, method=method, tokenizer=counter, turns=turns, checks=0, bad=0, last_used_at=now
                )
            )
    tokenizer_job.warn(engine, now)
    assert len(alerts) == 1
    assert "estimate with claude, 5 turns" in alerts[0]
    assert "995 turns counted by the vendor" in alerts[0]


@pytest.mark.skipif(
    not _TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)
def test_of_two_servers_one_downloads_and_both_count(store: LocalObjectStore, site: _Site) -> None:
    """A real advisory lock lets one server run the pass while the other one is at the same step."""
    schema = f"tokenizers_{uuid4().hex}"
    admin = create_engine(_TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(_TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    site.add("maker/new-1", "Maker/New-1")
    second_done = threading.Event()

    def slow_site(request: httpx.Request) -> httpx.Response:
        """Hold the pass of the first server until the second one ended its step.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        if request.url.path.startswith("/api/models/Maker"):
            assert second_done.wait(30)
        return site(request)

    try:
        Base.metadata.create_all(engine, tables=_TABLES, checkfirst=False)
        first, second = (
            tokenizer_job.TokenizerJob(engine, store, httpx.MockTransport(handler)) for handler in (slow_site, site)
        )
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(first._lead)
            with engine.connect() as connection:
                held = text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted")
                while not connection.scalar(held) and not running.done():
                    connection.rollback()
            second._lead()
            assert source_for("maker/new-1") is None
            second_done.set()
            running.result(60)
        assert len(site.paths("/resolve/")) == 1
        # The second server gets the file at its next step, and then it asks Hugging Face for nothing.
        stored_tokenizers.replace_state({}, [])
        second.tick()
        source = source_for("maker/new-1")
        assert token_count.count_parts("maker/new-1", [[_TEXT]], 60, source=source) == [_count(_tokenizer())]
        assert len(site.paths("/resolve/")) == 1
    finally:
        second_done.set()
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()
