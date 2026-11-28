"""Tests for the read-only replay route ``GET /optimizations/{id}/steps`` (SKY-726)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...storage import step_log_reader, tree_diff_reader
from ...storage.models import AgentStepModel, Base, JobModel
from ...storage.object_store import LocalObjectStore
from ...storage.shard_map import ShardMap, UnroutableRunError
from ...storage.step_log_store import StepLogStore
from ...storage.tree_store import TreeEntry, TreeStore
from ..auth import AuthenticatedUser
from ..errors import DomainError
from ..routers.optimizations import create_optimizations_router
from ..routers.optimizations import replay as replay_module
from .conftest import bypass_auth
from .mocks import FakeJobStore

RUN = "run-1"
TREE = "a" * 64
OWNER = AuthenticatedUser(username="alice", role="user", groups=())
STRANGER = AuthenticatedUser(username="bob", role="user", groups=())


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Return a SQLite engine with the schema and the run's job row.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The engine.
    """
    database = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    Base.metadata.create_all(database)
    with Session(database) as session:
        session.add(JobModel(optimization_id=RUN, username="alice", execution_generation=1))
        session.commit()
    return database


@pytest.fixture
def objects(tmp_path: Path) -> LocalObjectStore:
    """Return a local pack store.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The store.
    """
    return LocalObjectStore(tmp_path / "objects")


@pytest.fixture
def shard_engine(tmp_path: Path) -> Engine:
    """Return a second SQLite database with the schema, for the step log shard ``s2``.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The engine.
    """
    database = create_engine(f"sqlite:///{tmp_path / 's2.sqlite'}")
    Base.metadata.create_all(database)
    return database


def _record_shard(engine: Engine, name: str) -> None:
    """Record a step log shard on the run's job row.

    Args:
        engine: The main database.
        name: The shard name.
    """
    with Session(engine) as session:
        session.execute(update(JobModel).where(JobModel.optimization_id == RUN).values(step_log_shard=name))
        session.commit()


def _recorded_shard(engine: Engine) -> str | None:
    """Return the step log shard that the run's job row records.

    Args:
        engine: The main database.

    Returns:
        The shard name, or ``None``.
    """
    with Session(engine) as session:
        return session.scalar(select(JobModel.step_log_shard).where(JobModel.optimization_id == RUN))


@pytest.fixture
def step_log(engine: Engine, objects: LocalObjectStore) -> Iterator[StepLogStore]:
    """Yield a step log writer over the test engine, and close it after the test.

    Args:
        engine: The test engine.
        objects: The pack store.

    Yields:
        The writer.
    """
    store = StepLogStore(engine, objects, "w1", flush_window_seconds=60.0, shards=ShardMap(engine))
    yield store
    store.close()


def _commit(store: StepLogStore, agent_id: str, seq: int, kind: str, body: dict) -> None:
    """Commit one step at generation 1.

    Args:
        store: The writer.
        agent_id: The agent.
        seq: The step's position.
        kind: ``command`` or ``model``.
        body: The step body.
    """
    store.commit(
        run_id=RUN,
        agent_id=agent_id,
        seq=seq,
        kind=kind,
        execution_generation=1,
        grant_list_id="grants-1",
        body=body,
        tree_id=TREE if kind == "command" else None,
    )


def _client(
    engine: Engine,
    objects: LocalObjectStore | None,
    monkeypatch: pytest.MonkeyPatch,
    user: AuthenticatedUser = OWNER,
    shards: ShardMap | None = None,
) -> TestClient:
    """Mount the optimizations router over a fake job store that carries the test engine.

    Args:
        engine: The test engine.
        objects: The pack store the route reads, or ``None`` for a pod without one.
        monkeypatch: Pytest's monkeypatch fixture.
        user: The caller.
        shards: The route's shard map; a map of the main database only when ``None``.

    Returns:
        The client.
    """
    store = FakeJobStore()
    store.seed_job(RUN, payload_overview={"username": "alice"})
    store.engine = engine
    store.step_log_shards = shards or ShardMap(engine)
    monkeypatch.setattr(replay_module, "_pack_store", lambda: objects)
    app = FastAPI()
    app.include_router(create_optimizations_router(job_store=store, get_worker_ref=lambda: None))
    bypass_auth(app, user=user)

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``.

        Args:
            _request: Ignored request.
            exc: The raised error.

        Returns:
            The envelope.
        """
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})

    return TestClient(app, raise_server_exceptions=False)


def test_steps_page_each_agent_oldest_first(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route lists the agents, pages one agent's steps by seq, and returns each step's fields."""
    _commit(step_log, "agent-b", 0, "command", {"command": "ls", "stdout": "a\n", "stderr": "warn"})
    _commit(step_log, "agent-a", 2, "model", {"response": "third"})
    _commit(step_log, "agent-a", 0, "command", {"command": "make", "output": "ok\n"})
    _commit(step_log, "agent-a", 1, "model", {"generation": 1, "champion": "x"})
    step_log.flush()
    client = _client(engine, objects, monkeypatch)

    first = client.get(f"/optimizations/{RUN}/steps", params={"limit": 2})
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["agents"] == [{"agent_id": "agent-a", "step_count": 3}, {"agent_id": "agent-b", "step_count": 1}]
    assert page["agent_id"] == "agent-a"
    assert [step["seq"] for step in page["steps"]] == [0, 1]
    command, model = page["steps"]
    assert command["step_id"] == f"{RUN}:agent-a:0"
    assert (command["kind"], command["command"], command["output"], command["tree_id"]) == (
        "command",
        "make",
        "ok\n",
        TREE,
    )
    assert command["response"] is None
    assert model["tree_id"] is None
    assert '"champion": "x"' in model["response"]
    assert page["has_more"] is True
    assert page["next_after_seq"] == 1

    rest = client.get(f"/optimizations/{RUN}/steps", params={"limit": 2, "after_seq": 1}).json()
    assert [step["response"] for step in rest["steps"]] == ["third"]
    assert rest["has_more"] is False

    other = client.get(f"/optimizations/{RUN}/steps", params={"agent_id": "agent-b"}).json()
    assert other["steps"][0]["output"] == "a\n\nwarn"


def test_steps_since_start_a_few_steps_before_the_time(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``since`` page skips the old steps and keeps a few steps before the time as context."""
    for seq in range(100):
        _commit(step_log, "loop", seq, "command", {"command": f"step {seq}"})
    step_log.flush()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as session:
        for seq in range(100):
            session.execute(
                update(AgentStepModel)
                .where(AgentStepModel.run_id == RUN, AgentStepModel.seq == seq)
                .values(created_at=start + timedelta(minutes=seq))
            )
        session.commit()
    client = _client(engine, objects, monkeypatch)

    since = (start + timedelta(minutes=80, seconds=30)).isoformat()
    page = client.get(f"/optimizations/{RUN}/steps", params={"since": since, "limit": 5}).json()
    first = 80 - step_log_reader.SINCE_CONTEXT_STEPS + 1
    assert [step["seq"] for step in page["steps"]] == list(range(first, first + 5))
    assert page["has_more"] is True

    late = (start + timedelta(days=1)).isoformat()
    tail = client.get(f"/optimizations/{RUN}/steps", params={"since": late, "limit": 50}).json()
    assert tail["steps"][0]["seq"] == 100 - step_log_reader.SINCE_CONTEXT_STEPS
    early = client.get(f"/optimizations/{RUN}/steps", params={"since": "2020-01-01T00:00:00Z", "limit": 2}).json()
    assert [step["seq"] for step in early["steps"]] == [0, 1]
    assert client.get(f"/optimizations/{RUN}/steps", params={"since": "not a time"}).status_code == 422


def test_steps_cut_long_fields_and_skip_huge_bodies(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long field is cut to the cap, and a body above the read cap is not read at all."""
    monkeypatch.setattr(step_log_reader, "BODY_READ_MAX", 4 * step_log_reader.FIELD_MAX)
    _commit(step_log, "agent-a", 0, "command", {"command": "cat", "output": "x" * (step_log_reader.FIELD_MAX + 5)})
    _commit(step_log, "agent-a", 1, "command", {"command": "big", "output": "y" * (5 * step_log_reader.FIELD_MAX)})
    step_log.flush()

    long, huge = _client(engine, objects, monkeypatch).get(f"/optimizations/{RUN}/steps").json()["steps"]

    assert len(long["output"]) == step_log_reader.FIELD_MAX
    assert long["truncated"] is True
    assert long["command"] == "cat"
    assert (huge["command"], huge["output"], huge["truncated"]) == (None, None, True)


def test_steps_without_pack_store_list_rows_with_no_body(
    engine: Engine, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pod with no tree bucket still lists the steps, with no body fields."""
    _commit(step_log, "agent-a", 0, "command", {"command": "make"})
    step_log.flush()

    (step,) = _client(engine, None, monkeypatch).get(f"/optimizations/{RUN}/steps").json()["steps"]

    assert (step["seq"], step["tree_id"], step["command"], step["truncated"]) == (0, TREE, None, False)


def test_steps_of_a_run_with_no_steps_are_empty(
    engine: Engine, objects: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run with no flushed step returns no agents and no steps, and the read records no shard."""
    response = _client(engine, objects, monkeypatch).get(f"/optimizations/{RUN}/steps")

    assert response.status_code == 200, response.text
    assert response.json() == {"agents": [], "agent_id": None, "steps": [], "has_more": False, "next_after_seq": -1}
    with Session(engine) as session:
        assert session.scalar(select(JobModel.step_log_shard).where(JobModel.optimization_id == RUN)) is None
        assert session.scalar(select(func.count()).select_from(AgentStepModel)) == 0


def test_steps_are_owner_only(engine: Engine, objects: LocalObjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another user gets 404, the same as for an unknown run."""
    client = _client(engine, objects, monkeypatch, user=STRANGER)

    response = client.get(f"/optimizations/{RUN}/steps")
    unknown = _client(engine, objects, monkeypatch).get("/optimizations/nope/steps")

    assert response.status_code == 404
    assert response.json()["code"] == "optimization.not_found"
    assert unknown.status_code == 404


def test_steps_read_on_a_sharded_pod_record_no_shard(
    engine: Engine, shard_engine: Engine, objects: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a second shard in the map, a read of a run with no shard record leaves the record empty."""
    shards = ShardMap(engine, {"s2": shard_engine})

    response = _client(engine, objects, monkeypatch, shards=shards).get(f"/optimizations/{RUN}/steps")

    assert response.status_code == 200, response.text
    assert response.json()["steps"] == []
    assert _recorded_shard(engine) is None


def test_steps_are_read_from_the_recorded_shard(
    engine: Engine, shard_engine: Engine, objects: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that records ``s2`` has its steps on ``s2``, and the route returns them."""
    _record_shard(engine, "s2")
    shards = ShardMap(engine, {"s2": shard_engine})
    writer = StepLogStore(engine, objects, "w1", flush_window_seconds=60.0, shards=shards)
    try:
        _commit(writer, "agent-a", 0, "command", {"command": "make"})
        writer.flush()
    finally:
        writer.close()
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(AgentStepModel)) == 0

    page = _client(engine, objects, monkeypatch, shards=shards).get(f"/optimizations/{RUN}/steps").json()

    assert [(step["seq"], step["command"]) for step in page["steps"]] == [(0, "make")]
    assert _recorded_shard(engine) == "s2"


def test_steps_of_a_run_on_an_unknown_shard_fail(engine: Engine, objects: LocalObjectStore) -> None:
    """A run that records a shard this pod does not have fails with ``UnroutableRunError``."""
    _record_shard(engine, "s9")

    with pytest.raises(UnroutableRunError):
        step_log_reader.read_step_page(engine, ShardMap(engine), objects, RUN, agent_id=None, after_seq=-1, limit=20)


def test_steps_whose_pack_is_gone_show_with_no_body(
    tmp_path: Path,
    engine: Engine,
    objects: LocalObjectStore,
    step_log: StepLogStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A step whose pack the store no longer has still shows, with no body fields."""
    _commit(step_log, "agent-a", 0, "command", {"command": "make"})
    step_log.flush()
    packs = [path for path in (tmp_path / "objects").rglob("*") if path.is_file()]
    assert packs
    for path in packs:
        path.unlink()

    response = _client(engine, objects, monkeypatch).get(f"/optimizations/{RUN}/steps")

    assert response.status_code == 200, response.text
    (step,) = response.json()["steps"]
    assert (step["seq"], step["command"], step["truncated"]) == (0, None, False)


def test_steps_read_a_body_of_exactly_the_read_cap(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A body of exactly ``BODY_READ_MAX`` bytes is read; one byte less of cap skips it."""
    _commit(step_log, "agent-a", 0, "command", {"command": "make"})
    step_log.flush()
    with Session(engine) as session:
        length = session.scalar(select(AgentStepModel.pack_length))
    client = _client(engine, objects, monkeypatch)

    monkeypatch.setattr(step_log_reader, "BODY_READ_MAX", length)
    (at_cap,) = client.get(f"/optimizations/{RUN}/steps").json()["steps"]
    monkeypatch.setattr(step_log_reader, "BODY_READ_MAX", length - 1)
    (over_cap,) = client.get(f"/optimizations/{RUN}/steps").json()["steps"]

    assert (at_cap["command"], at_cap["truncated"]) == ("make", False)
    assert (over_cap["command"], over_cap["truncated"]) == (None, True)


def test_steps_show_scorer_calls_and_model_text(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scorer call shows its name; a command its exit code; a model body its text."""
    _commit(
        step_log,
        "loop",
        0,
        "command",
        {"call": "evaluate", "result": {"score": 0.84, "side_info": {"feedback": "/docs: seo 1.00"}}},
    )
    _commit(step_log, "loop", 1, "command", {"command": "test -e x", "exit_code": 1, "stdout": "", "stderr": "no"})
    _commit(step_log, "loop", 2, "model", {"cost_cents": "0", "text": "I'll read the brief."})
    step_log.flush()

    scorer, command, model = _client(engine, objects, monkeypatch).get(f"/optimizations/{RUN}/steps").json()["steps"]

    assert (scorer["call"], scorer["output"], scorer["exit_code"]) == ("evaluate", None, None)
    assert "score" not in scorer
    assert (command["call"], command["exit_code"], command["output"]) == (None, 1, "no")
    assert model["response"] == "I'll read the brief."


def _tree(store: TreeStore, files: dict[str, bytes]) -> str:
    """Store a tree of files under a ``src/`` subtree, plus a root ``README``.

    Args:
        store: The tree store.
        files: File names under ``src/`` and their bytes.

    Returns:
        The root tree id.
    """
    src = store.put_tree(RUN, [TreeEntry(name, "file", store.put_blob(RUN, data)) for name, data in files.items()])
    readme = store.put_blob(RUN, b"same\n")
    return store.put_tree(RUN, [TreeEntry("README", "file", readme), TreeEntry("src", "tree", src)])


def test_diff_lists_changed_files_with_text(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The diff lists added, removed and modified files under subtrees, and skips unchanged ones."""
    trees = TreeStore(step_log)
    base = _tree(trees, {"a.py": b"x = 1\n", "gone.py": b"old\n", "img.bin": b"\xff\xfe"})
    head = _tree(trees, {"a.py": b"x = 2\n", "new.py": b"new\n", "img.bin": b"\xff\xfd"})
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    assert response.status_code == 200, response.text
    diff = response.json()
    assert (diff["files_omitted"], diff["partial"]) == (0, False)
    assert [(f["path"], f["status"], f["before"], f["after"], f["binary"]) for f in diff["files"]] == [
        ("src/a.py", "modified", "x = 1\n", "x = 2\n", False),
        ("src/gone.py", "removed", "old\n", None, False),
        ("src/img.bin", "modified", None, None, True),
        ("src/new.py", "added", None, "new\n", False),
    ]


def test_diff_counts_the_files_past_the_file_cap(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The diff lists the first files up to the cap and counts the rest as omitted."""
    monkeypatch.setattr(tree_diff_reader, "DIFF_FILES_MAX", 2)
    trees = TreeStore(step_log)
    base = _tree(trees, {})
    head = _tree(trees, {"a.py": b"a\n", "b.py": b"b\n", "c.py": b"c\n"})
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    diff = response.json()
    assert [f["path"] for f in diff["files"]] == ["src/a.py", "src/b.py"]
    assert (diff["files_omitted"], diff["partial"]) == (1, False)


def test_diff_lists_no_file_that_a_cut_walk_did_not_reach(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A walk cut at the entry cap lists the change it reached and no file past the cut."""
    monkeypatch.setattr(tree_diff_reader, "TREE_ENTRIES_MAX", 3)
    trees = TreeStore(step_log)

    def flat(files: dict[str, bytes]) -> str:
        """Store a tree of top-level files and return its id.

        Args:
            files: Each file's name and content.

        Returns:
            The tree's object id.
        """
        return trees.put_tree(RUN, [TreeEntry(name, "file", trees.put_blob(RUN, body)) for name, body in files.items()])

    base = flat({"a": b"a", "b": b"b", "c": b"c", "d": b"d", "e": b"e"})
    head = flat({"a": b"a", "b": b"b2", "c": b"c", "d": b"d", "e": b"e2", "znew": b"z"})
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    diff = response.json()
    assert [(f["path"], f["status"]) for f in diff["files"]] == [("b", "modified")]
    assert diff["partial"] is True


def test_diff_skips_a_large_folder_that_is_the_same_on_both_sides(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-id folder past the entry cap does not count, so the diff still lists the real change in full."""
    trees = TreeStore(step_log)
    blob = trees.put_blob(RUN, b"vendored\n")
    vendor = trees.put_tree(RUN, [TreeEntry(f"lib{n:05}.py", "file", blob) for n in range(25_000)])

    def root(app: bytes) -> str:
        """Store a root with the shared ``vendor/`` folder and one ``src/app.py``.

        Args:
            app: The bytes of ``src/app.py``.

        Returns:
            The root tree id.
        """
        src = trees.put_tree(RUN, [TreeEntry("app.py", "file", trees.put_blob(RUN, app))])
        return trees.put_tree(RUN, [TreeEntry("src", "tree", src), TreeEntry("vendor", "tree", vendor)])

    base, head = root(b"x = 1\n"), root(b"x = 2\n")
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    diff = response.json()
    assert [(f["path"], f["status"], f["before"], f["after"]) for f in diff["files"]] == [
        ("src/app.py", "modified", "x = 1\n", "x = 2\n")
    ]
    assert (diff["files_omitted"], diff["partial"]) == (0, False)


def test_diff_of_a_folder_that_became_a_file_lists_both_sides(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder replaced by a file of the same name lists the folder's files as removed and the file as added."""
    trees = TreeStore(step_log)
    folder = trees.put_tree(RUN, [TreeEntry("inner.py", "file", trees.put_blob(RUN, b"in\n"))])
    base = trees.put_tree(RUN, [TreeEntry("thing", "tree", folder)])
    head = trees.put_tree(RUN, [TreeEntry("thing", "file", trees.put_blob(RUN, b"file\n"))])
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    assert [(f["path"], f["status"]) for f in response.json()["files"]] == [
        ("thing", "added"),
        ("thing/inner.py", "removed"),
    ]


def test_diff_shows_a_file_past_the_text_cap_as_binary(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text file at the text cap shows its text; one past the cap is marked binary with no text."""
    monkeypatch.setattr(tree_diff_reader, "BLOB_TEXT_MAX", 10)
    trees = TreeStore(step_log)
    base = _tree(trees, {})
    head = _tree(trees, {"at_cap.py": b"x" * 10, "past_cap.py": b"x" * 11})
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    assert [(f["path"], f["after"], f["binary"]) for f in response.json()["files"]] == [
        ("src/at_cap.py", "x" * 10, False),
        ("src/past_cap.py", None, True),
    ]


def test_diff_of_a_tree_of_only_folders_stops_at_the_entry_cap(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Folders count toward the entry cap, so a wide tree with no files stops there and says it is partial."""
    monkeypatch.setattr(tree_diff_reader, "TREE_ENTRIES_MAX", 5)
    trees = TreeStore(step_log)
    empty = trees.put_tree(RUN, [])
    old_leaf = trees.put_tree(RUN, [TreeEntry("only", "tree", empty)])
    new_leaf = trees.put_tree(RUN, [TreeEntry("only", "tree", trees.put_tree(RUN, [TreeEntry("x", "tree", empty)]))])
    base = trees.put_tree(RUN, [TreeEntry(f"d{n}", "tree", old_leaf) for n in range(6)])
    head = trees.put_tree(RUN, [TreeEntry(f"d{n}", "tree", new_leaf) for n in range(6)])
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"files": [], "files_omitted": 0, "partial": True}


def test_diff_of_a_deep_chain_of_long_names_stops_at_the_path_budget(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The built paths count toward a character budget, so a deep chain of long names stops and says it is partial."""
    monkeypatch.setattr(tree_diff_reader, "TREE_PATH_CHARS_MAX", 2_000)
    trees = TreeStore(step_log)

    def chain(leaf: bytes) -> str:
        """Store a deep chain of long folder names over one file and return its root id.

        Args:
            leaf: The file's bytes.

        Returns:
            The root tree id.
        """
        node = trees.put_tree(RUN, [TreeEntry("leaf.py", "file", trees.put_blob(RUN, leaf))])
        for depth in range(10):
            node = trees.put_tree(RUN, [TreeEntry(f"{depth}{'d' * 200}", "tree", node)])
        return node

    base, head = chain(b"x = 1\n"), chain(b"x = 2\n")
    step_log.flush()

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"files": [], "files_omitted": 0, "partial": True}


def test_diff_skips_a_tree_object_past_the_byte_cap(
    engine: Engine, objects: LocalObjectStore, step_log: StepLogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tree object longer than the byte cap is not read, and the diff says it is partial."""
    trees = TreeStore(step_log)
    base = _tree(trees, {"a.py": b"x = 1\n"})
    head = _tree(trees, {"a.py": b"x = 2\n"})
    step_log.flush()
    monkeypatch.setattr(tree_diff_reader, "TREE_OBJECT_BYTES_MAX", 10)

    response = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": base, "head": head}
    )

    assert response.json() == {"files": [], "files_omitted": 0, "partial": True}


def test_diff_is_owner_only_and_checks_tree_ids(
    engine: Engine, objects: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another user gets 404, a malformed tree id gets 422, and an unknown tree gives a partial empty diff."""
    params = {"base": TREE, "head": "b" * 64}

    stranger = _client(engine, objects, monkeypatch, user=STRANGER).get(
        f"/optimizations/{RUN}/steps/diff", params=params
    )
    bad = _client(engine, objects, monkeypatch).get(
        f"/optimizations/{RUN}/steps/diff", params={"base": "x", "head": TREE}
    )
    unknown = _client(engine, objects, monkeypatch).get(f"/optimizations/{RUN}/steps/diff", params=params)

    assert stranger.status_code == 404
    assert bad.status_code == 422
    assert unknown.json() == {"files": [], "files_omitted": 0, "partial": True}
