"""Tests for the content-addressed tree store and its share of the stored-bytes footprint."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.sandbox.trees import tar_to_tree, tree_to_tar
from core.storage import step_log_store
from core.storage.models import Base, JobModel, TreeObjectModel
from core.storage.object_store import LocalObjectStore
from core.storage.step_log_store import ObjectTooLargeError, StepLogStore
from core.storage.tree_compactor import TreeCompactor
from core.storage.tree_store import TreeEntry, TreeStore, decode_tree, encode_blob, encode_tree, object_id_of
from core.storage.usage import compute_user_storage
from core.worker.step_recovery import open_step_log


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Return a SQLite file engine with the schema and three jobs of two accounts.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The engine.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(JobModel(optimization_id="job-ada", username="ada", execution_generation=1))
        session.add(JobModel(optimization_id="job-ada-2", username="ada", execution_generation=1))
        session.add(JobModel(optimization_id="job-bob", username="bob", execution_generation=1))
        session.commit()
    return engine


@pytest.fixture
def step_log(engine: Engine, tmp_path: Path) -> Iterator[StepLogStore]:
    """Yield a step log with a long window, so only explicit flushes write.

    Args:
        engine: The test engine.
        tmp_path: Pytest's temporary folder.

    Yields:
        The step log; it closes after the test.
    """
    store = StepLogStore(engine, LocalObjectStore(tmp_path / "objects"), "w1", flush_window_seconds=60.0)
    yield store
    store.close()


def _tree_rows(engine: Engine) -> int:
    """Return the number of tree object rows.

    Args:
        engine: The test engine.

    Returns:
        The row count.
    """
    with Session(engine) as session:
        return int(session.scalar(select(func.count()).select_from(TreeObjectModel)) or 0)


def test_the_same_content_gets_the_same_id_in_any_entry_order() -> None:
    """Ids are SHA-256 hashes of the stored bytes; entry order does not change a tree id."""
    blob = object_id_of(encode_blob(b"print(1)\n"))
    a = TreeEntry("a.py", "file", blob)
    b = TreeEntry("run.sh", "exec", blob)

    assert blob == object_id_of(encode_blob(b"print(1)\n"))
    assert blob != object_id_of(encode_blob(b"print(2)\n"))
    assert object_id_of(encode_tree([a, b])) == object_id_of(encode_tree([b, a]))
    assert object_id_of(encode_tree([a])) != object_id_of(encode_blob(encode_tree([a])[5:]))


@pytest.mark.parametrize(
    "entry",
    [
        TreeEntry("", "file", "a" * 64),
        TreeEntry("..", "file", "a" * 64),
        TreeEntry("a/b", "file", "a" * 64),
        TreeEntry("a", "socket", "a" * 64),
        TreeEntry("a", "file", "not-a-hash"),
    ],
)
def test_a_bad_tree_entry_is_refused(entry: TreeEntry) -> None:
    """A tree refuses unsafe names, unknown modes and ids that are not hashes."""
    with pytest.raises(ValueError):
        encode_tree([entry])


@pytest.mark.parametrize("name", [".git", ".GIT", ".Git", ".git.", ".git ", "git~1", ".g\u200cit"])
def test_a_git_name_in_any_letter_case_is_refused(name: str) -> None:
    """A ``.git`` entry in any letter case makes no tree, as a file or as a folder (SKY-810)."""
    with pytest.raises(ValueError, match="bad tree entry name"):
        encode_tree([TreeEntry(name, "file", "a" * 64)])
    with pytest.raises(ValueError, match="bad tree entry name"):
        encode_tree([TreeEntry(name, "tree", "a" * 64)])


@pytest.mark.parametrize("path", [".git/config", "a/.GIT/x", ".Git"])
def test_a_tree_with_a_git_path_part_stores_nothing(step_log, engine, path: str) -> None:
    """The tree that holds the ``.git`` part raises and stores nothing, in the buffer or a pack (SKY-810).

    The trees below the ``.git`` part are valid and stay stored; only the
    refused tree and the trees above it never reach the store.
    """
    trees = TreeStore(step_log)
    *folders, leaf = path.split("/")
    object_id = trees.put_blob("job-ada", b"x")
    mode = "file"
    name = leaf
    while name.lower() != ".git":
        object_id = trees.put_tree("job-ada", [TreeEntry(name, mode, object_id)])
        mode, name = "tree", folders.pop()

    step_log.flush()
    rows_before = _tree_rows(engine)
    with pytest.raises(ValueError, match="bad tree entry name"):
        trees.put_tree("job-ada", [TreeEntry(name, mode, object_id)])
    step_log.flush()

    assert _tree_rows(engine) == rows_before


@pytest.mark.parametrize("name", [".gitignore", ".gitattributes", "x.git", ".github", "git"])
def test_names_near_git_stay_allowed(name: str) -> None:
    """Only the exact ``.git`` name is refused; names that only contain it stay valid."""
    assert decode_tree(encode_tree([TreeEntry(name, "file", "a" * 64)])) == [TreeEntry(name, "file", "a" * 64)]


def test_a_folder_named_x_git_holds_files(step_log) -> None:
    """``a.git/b`` stores and reads back as before."""
    trees = TreeStore(step_log)
    blob = trees.put_blob("job-ada", b"b")
    sub = trees.put_tree("job-ada", [TreeEntry("b", "file", blob)])
    root = trees.put_tree("job-ada", [TreeEntry("a.git", "tree", sub)])

    assert trees.get_tree("job-ada", root) == [TreeEntry("a.git", "tree", sub)]
    assert trees.get_tree("job-ada", sub) == [TreeEntry("b", "file", blob)]


def test_a_tree_refuses_the_same_name_twice() -> None:
    """Two entries with one name make no tree."""
    with pytest.raises(ValueError, match="same name"):
        encode_tree([TreeEntry("a", "file", "a" * 64), TreeEntry("a", "exec", "b" * 64)])


def test_a_tree_reads_from_the_buffer_and_then_from_its_pack(step_log, engine, tmp_path) -> None:
    """Before the flush the blob and tree come from the buffer; after it, a new reader gets them from the pack."""
    trees = TreeStore(step_log)
    blob = trees.put_blob("job-ada", b"hello\n")
    sub = trees.put_tree("job-ada", [TreeEntry("greeting.txt", "file", blob)])
    root = trees.put_tree("job-ada", [TreeEntry("docs", "tree", sub), TreeEntry("main.txt", "file", blob)])

    assert _tree_rows(engine) == 0
    assert trees.get_blob("job-ada", blob) == b"hello\n"
    assert [entry.name for entry in trees.get_tree("job-ada", root)] == ["docs", "main.txt"]

    step_log.flush()
    reader_log = StepLogStore(engine, LocalObjectStore(tmp_path / "objects"), "w2", flush_window_seconds=60.0)
    try:
        reader = TreeStore(reader_log)
        assert _tree_rows(engine) == 3
        assert reader.get_tree("job-ada", sub) == [TreeEntry("greeting.txt", "file", blob)]
        assert reader.get_blob("job-ada", blob) == b"hello\n"
        assert reader.get_blob("job-ada", "f" * 64) is None
    finally:
        reader_log.close()


def test_another_account_cannot_read_the_object_before_or_after_the_flush(step_log) -> None:
    """Before its flush only the writing run reads an object; after it, every run of the owner and no other account."""
    trees = TreeStore(step_log)
    blob = trees.put_blob("job-ada", b"secret")
    root = trees.put_tree("job-ada", [TreeEntry("secret.txt", "file", blob)])

    assert trees.get_blob("job-ada", blob) == b"secret"
    assert trees.get_blob("job-bob", blob) is None
    assert trees.get_tree("job-bob", root) is None
    step_log.flush()

    assert trees.get_blob("job-bob", blob) is None
    assert trees.get_tree("job-bob", root) is None
    assert trees.get_blob("job-ada-2", blob) == b"secret"
    assert trees.get_tree("job-ada-2", root) == [TreeEntry("secret.txt", "file", blob)]


def test_a_repeated_object_is_stored_once_per_account(step_log, engine) -> None:
    """The same blob twice in one account is one row; another account gets its own row."""
    trees = TreeStore(step_log)
    first = trees.put_blob("job-ada", b"same")
    assert trees.put_blob("job-ada", b"same") == first
    step_log.flush()
    trees.put_blob("job-ada", b"same")
    trees.put_blob("job-bob", b"same")
    step_log.flush()

    with Session(engine) as session:
        owners = sorted(session.scalars(select(TreeObjectModel.username).where(TreeObjectModel.object_id == first)))
    assert owners == ["ada", "bob"]


def test_a_capped_blob_read_refuses_a_larger_blob_before_it_loads(step_log, monkeypatch) -> None:
    """A capped read compares the stored length to the cap first, with the read rules of an uncapped read.

    Before the flush the length is the buffer's; after it, the pack row's, and a read that passes the cap finds
    its object in one pack lookup. A blob above the cap reads no range of the pack.

    Args:
        step_log: The step log under the tree store.
        monkeypatch: Pytest's patcher, for the lookup and range records.
    """
    trees = TreeStore(step_log)
    big = b"\0" * 1000
    blob = trees.put_blob("job-ada", big)
    empty = trees.put_blob("job-ada", b"")
    lookups: list[str] = []
    ranges: list[int | None] = []
    locate, get = StepLogStore._object_location, LocalObjectStore.get

    def located(store: StepLogStore, run_id: str, object_id: str) -> tuple[str, int, int] | None:
        """Record a pack lookup.

        Args:
            store: The step log.
            run_id: The job that reads.
            object_id: The object's id.

        Returns:
            The object's pack key, offset and length.
        """
        lookups.append(object_id)
        return locate(store, run_id, object_id)

    def ranged(store: LocalObjectStore, key: str, offset: int = 0, length: int | None = None) -> bytes:
        """Record the length of a range read.

        Args:
            store: The object store.
            key: The pack key.
            offset: The first byte.
            length: The bytes to read; ``None`` reads to the end.

        Returns:
            The bytes of the range.
        """
        ranges.append(length)
        return get(store, key, offset, length)

    monkeypatch.setattr(StepLogStore, "_object_location", located)
    monkeypatch.setattr(LocalObjectStore, "get", ranged)

    with pytest.raises(ObjectTooLargeError) as before:
        trees.get_blob("job-ada", blob, max_bytes=999)
    assert before.value.size == 1000
    assert trees.get_blob("job-ada", blob, max_bytes=1000) == big
    assert trees.get_blob("job-ada", empty, max_bytes=0) == b""
    assert trees.get_blob("job-bob", blob, max_bytes=0) is None
    step_log.flush()
    lookups.clear()
    ranges.clear()

    with pytest.raises(ObjectTooLargeError) as after:
        trees.get_blob("job-ada-2", blob, max_bytes=999)
    assert after.value.size == 1000
    assert ranges == []
    lookups.clear()
    assert trees.get_blob("job-ada", blob, max_bytes=1000) == big
    assert lookups == [blob]
    assert ranges == [len(encode_blob(big))]
    assert trees.get_blob("job-ada", empty, max_bytes=0) == b""
    assert trees.get_blob("job-bob", blob, max_bytes=0) is None
    assert trees.get_blob("job-ada", "f" * 64, max_bytes=0) is None


@pytest.fixture
def cached_log(engine: Engine, tmp_path: Path) -> Iterator[StepLogStore]:
    """Yield a step log with a read cache, over the same object folder as ``step_log``.

    Args:
        engine: The test engine.
        tmp_path: Pytest's temporary folder.

    Yields:
        The step log; it closes after the test.
    """
    store = StepLogStore(
        engine, LocalObjectStore(tmp_path / "objects"), "w2", flush_window_seconds=60.0, object_cache_bytes=10_000
    )
    yield store
    store.close()


@pytest.fixture
def trips(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Return a list that gets each SQL statement and each object store read of the test.

    Args:
        engine: The test engine.
        monkeypatch: Pytest's patcher.

    Returns:
        The live list; a test clears it.
    """
    seen: list[str] = []
    get = LocalObjectStore.get

    def read(store: LocalObjectStore, key: str, offset: int = 0, length: int | None = None) -> bytes:
        """Record a pack read.

        Args:
            store: The object store.
            key: The pack key.
            offset: The first byte.
            length: The bytes to read; ``None`` reads to the end.

        Returns:
            The bytes of the range.
        """
        seen.append(f"GET {key}")
        return get(store, key, offset, length)

    def executed(connection: Any, cursor: Any, statement: str, *_: Any) -> None:
        """Record a SQL statement.

        Args:
            connection: The connection.
            cursor: The driver's cursor.
            statement: The SQL text.
            *_: The parameters and the execution context.
        """
        seen.append(statement)

    monkeypatch.setattr(LocalObjectStore, "get", read)
    event.listen(engine, "before_cursor_execute", executed)
    return seen


def _is_a_full_read(trips: list[str]) -> bool:
    """Return whether the trips are those of one read past the cache: the owner check first, and one pack read last.

    Args:
        trips: The recorded trips.

    Returns:
        Whether they are.
    """
    packs = [trip for trip in trips if trip.startswith("GET ")]
    return "jobs.username" in trips[0] and packs == trips[-1:]


def test_the_read_cache_answers_a_repeated_read_with_no_trip(step_log, cached_log, trips) -> None:
    """An object that the store wrote needs no trip; one that another store wrote needs them only once."""
    own = TreeStore(cached_log).put_blob("job-ada", b"own")
    other = TreeStore(step_log).put_blob("job-ada", b"other")
    cached_log.flush()
    step_log.flush()
    trees = TreeStore(cached_log)
    trips.clear()

    assert trees.get_blob("job-ada", own) == b"own"
    assert trips == []
    assert trees.get_blob("job-ada", other) == b"other"
    assert _is_a_full_read(trips)
    trips.clear()
    assert trees.get_blob("job-ada", other) == b"other"
    assert trips == []


def test_a_store_with_no_cache_option_reads_the_pack_each_time(step_log, trips) -> None:
    """The cache is off by default, so a chat's store keeps no objects."""
    trees = TreeStore(step_log)
    blob = trees.put_blob("job-ada", b"x")
    step_log.flush()

    for _ in range(2):
        trips.clear()
        assert trees.get_blob("job-ada", blob) == b"x"
        assert _is_a_full_read(trips)
    assert step_log._object_cache == {}


def test_the_step_log_of_a_run_has_the_read_cache(engine, tmp_path, trips) -> None:
    """The store that a run's process opens keeps the run's objects."""
    log = open_step_log(engine, LocalObjectStore(tmp_path / "objects"), "w3")
    try:
        trees = TreeStore(log)
        blob = trees.put_blob("job-ada", b"x")
        log.flush()
        trips.clear()
        assert trees.get_blob("job-ada", blob) == b"x"
        assert trips == []
    finally:
        log.close()


def test_a_cached_object_is_not_visible_to_another_account(cached_log, trips) -> None:
    """A hit is only for the run that has the entry: each other run passes its own owner check."""
    trees = TreeStore(cached_log)
    blob = trees.put_blob("job-ada", b"x")
    cached_log.flush()
    assert trees.get_blob("job-ada", blob) == b"x"

    assert trees.get_blob("job-bob", blob) is None
    assert trees.get_blob("job-gone", blob) is None
    trips.clear()
    assert trees.get_blob("job-ada-2", blob) == b"x"
    assert _is_a_full_read(trips)


def test_the_read_cache_does_not_keep_a_miss(step_log, cached_log) -> None:
    """An object that another run of the account stores after a miss is found."""
    blob = object_id_of(encode_blob(b"later"))
    assert TreeStore(cached_log).get_blob("job-ada", blob) is None

    TreeStore(step_log).put_blob("job-ada-2", b"later")
    step_log.flush()

    assert TreeStore(cached_log).get_blob("job-ada", blob) == b"later"


def test_the_read_cache_does_not_keep_a_damaged_read(step_log, cached_log, monkeypatch) -> None:
    """A read that does not match its id fails one time; the next read gets the object from its pack again."""
    blob = TreeStore(step_log).put_blob("job-ada", b"hello")
    step_log.flush()
    trees = TreeStore(cached_log)
    get = LocalObjectStore.get
    with monkeypatch.context() as damaged:
        damaged.setattr(LocalObjectStore, "get", lambda *args: get(*args)[:-1] + b"?")
        with pytest.raises(ValueError, match="does not match"):
            trees.get_blob("job-ada", blob)

    assert trees.get_blob("job-ada", blob) == b"hello"


def test_a_capped_read_refuses_a_cached_object(cached_log, trips) -> None:
    """The byte cap of a read also holds for a hit, with the file's length in the error."""
    trees = TreeStore(cached_log)
    blob = trees.put_blob("job-ada", b"\0" * 1000)
    cached_log.flush()
    trips.clear()

    with pytest.raises(ObjectTooLargeError) as refused:
        trees.get_blob("job-ada", blob, max_bytes=999)
    assert refused.value.size == 1000
    assert trees.get_blob("job-ada", blob, max_bytes=1000) == b"\0" * 1000
    assert trips == []


def test_a_full_read_cache_keeps_its_first_objects_and_stays_in_its_cap(cached_log, trips, monkeypatch) -> None:
    """A full cache evicts nothing, the cap counts the overhead of an entry, and a large object stays out."""
    monkeypatch.setattr(step_log_store, "OBJECT_CACHE_ENTRY_MAX", 5000)
    trees = TreeStore(cached_log)
    large = trees.put_blob("job-ada", b"\1" * 5000)
    blobs = [trees.put_blob("job-ada", bytes([number]) * 2000) for number in range(10)]
    tiny = [trees.put_blob("job-ada", b"%d" % number) for number in range(100)]
    cached_log.flush()

    cached = cached_log._object_cache
    assert ("job-ada", large) not in cached
    assert [("job-ada", blob) in cached for blob in blobs] == [True] * 4 + [False] * 6
    assert 0 < sum(("job-ada", blob) in cached for blob in tiny) < 100
    used = sum(len(data) + step_log_store.OBJECT_CACHE_ENTRY_OVERHEAD for data in cached.values())
    assert used == cached_log._object_cache_bytes <= 10_000
    kept = dict(cached)
    assert trees.get_blob("job-ada", blobs[9]) == bytes([9]) * 2000
    assert cached == kept
    trips.clear()
    assert trees.get_blob("job-ada", blobs[0]) == bytes([0]) * 2000
    assert trips == []


def test_objects_stay_readable_after_the_compactor_moved_them_and_deleted_their_pack(
    engine, step_log, cached_log, tmp_path
) -> None:
    """The cache holds bytes and no pack location, so a moved object that it does not hold also reads right."""
    objects = LocalObjectStore(tmp_path / "objects")
    trees = TreeStore(cached_log)
    writer = TreeStore(step_log)
    blobs = []
    for data in (b"one", b"two"):
        blobs.append(writer.put_blob("job-ada", data))
        step_log.flush()
    old = objects.list("packs/")
    assert trees.get_blob("job-ada", blobs[0]) == b"one"

    compactor = TreeCompactor(engine, objects, objects.delete, min_age_seconds=0, grace_seconds=0)
    # A grace time of 0 fails a merge that takes any time, and the delete below needs it.
    TreeCompactor(engine, objects, objects.delete, min_age_seconds=0).merge()
    compactor.remove_retired()
    assert len(old) == 2
    assert objects.list("packs/") == []

    assert [trees.get_blob("job-ada", blob) for blob in blobs] == [b"one", b"two"]


def test_a_cached_tree_gives_the_same_tar_with_modes_links_and_binary_files(cached_log, trips) -> None:
    """A tree with a binary file, an executable and a link comes out of the cache as it went in."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        for name, content, mode in (("d/raw.bin", bytes(range(256)), 0o644), ("d/run.sh", b"#!/bin/sh\n", 0o755)):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), mode
            tar.addfile(info, io.BytesIO(content))
        link = tarfile.TarInfo("d/link")
        link.type, link.linkname = tarfile.SYMTYPE, "run.sh"
        tar.addfile(link)
    trees = TreeStore(cached_log)
    tree = tar_to_tree(trees, "job-ada", data.getvalue())
    before = tree_to_tar(trees, "job-ada", tree)
    cached_log.flush()
    trips.clear()

    after = tree_to_tar(trees, "job-ada", tree)
    assert trips == []
    with tarfile.open(fileobj=io.BytesIO(before)) as first, tarfile.open(fileobj=io.BytesIO(after)) as second:
        read = [
            [(m.name, m.type, m.mode, m.linkname, file.read() if (file := tar.extractfile(m)) else None) for m in tar]
            for tar in (first, second)
        ]
    assert read[0] == read[1]
    assert ("d/raw.bin", bytes(range(256))) in {(row[0].removeprefix("./"), row[4]) for row in read[1]}
    assert tar_to_tree(trees, "job-ada", after) == tree


def test_a_blob_read_as_a_tree_or_a_changed_object_is_refused(step_log) -> None:
    """A read checks the hash and the object type."""
    trees = TreeStore(step_log)
    blob = trees.put_blob("job-ada", b"x")
    step_log.put_object("job-ada", "e" * 64, encode_blob(b"y"))

    with pytest.raises(ValueError, match="not a tree"):
        trees.get_tree("job-ada", blob)
    with pytest.raises(ValueError, match="does not match"):
        trees.get_blob("job-ada", "e" * 64)


def test_tree_bytes_count_toward_the_owner_footprint(step_log, engine) -> None:
    """Flushed tree bytes add to the owner's stored bytes, and only to that owner's."""
    before_ada = compute_user_storage(engine, "ada")
    before_bob = compute_user_storage(engine, "bob")
    trees = TreeStore(step_log)
    blob = trees.put_blob("job-ada", b"z" * 1000)
    trees.put_tree("job-ada", [TreeEntry("z.bin", "file", blob)])
    step_log.flush()

    with Session(engine) as session:
        stored = int(session.scalar(select(func.sum(TreeObjectModel.byte_size))) or 0)
    after_ada = compute_user_storage(engine, "ada")
    assert stored > 1000
    assert after_ada.total - before_ada.total == stored
    assert after_ada.breakdown["optimizations"] - before_ada.breakdown["optimizations"] == stored
    assert compute_user_storage(engine, "bob").total == before_bob.total


@pytest.fixture
def ranges(monkeypatch) -> list[tuple[str, int, int | None]]:
    """Return the record of each range read of the object store.

    Args:
        monkeypatch: Pytest's patcher.

    Returns:
        The pack key, offset and length of each GET, in order.
    """
    record: list[tuple[str, int, int | None]] = []
    get = LocalObjectStore.get

    def recorded(store: LocalObjectStore, key: str, offset: int = 0, length: int | None = None) -> bytes:
        """Record a range read.

        Args:
            store: The object store.
            key: The pack key.
            offset: The first byte.
            length: The bytes to read; ``None`` reads to the end.

        Returns:
            The bytes of the range.
        """
        record.append((key, offset, length))
        return get(store, key, offset, length)

    monkeypatch.setattr(LocalObjectStore, "get", recorded)
    return record


def _statements(engine: Engine) -> list[tuple[str, int]]:
    """Record each statement on an engine from now on.

    Args:
        engine: The engine.

    Returns:
        The SQL text and the number of bind values of each statement, in order.
    """
    seen: list[tuple[str, int]] = []
    event.listen(engine, "before_cursor_execute", lambda *args: seen.append((args[2], len(args[3]))))
    return seen


def test_a_batch_read_never_gives_an_object_of_another_account(step_log, ranges) -> None:
    """A group that mixes the ids of two accounts gives each reader only its own objects, and reads no other bytes."""
    trees = TreeStore(step_log)
    ada, bob = trees.put_blob("job-ada", b"ada's"), trees.put_blob("job-bob", b"bob's")
    both = trees.put_blob("job-ada", b"both")
    trees.put_blob("job-bob", b"both")
    root = trees.put_tree("job-ada", [TreeEntry("a", "file", ada)])
    step_log.flush()
    ids = [bob, ada, both, bob]

    assert list(trees.get_blobs("job-ada-2", ids)) == [(bob, None), (ada, b"ada's"), (both, b"both"), (bob, None)]
    assert list(trees.get_blobs("job-bob", ids)) == [(bob, b"bob's"), (ada, None), (both, b"both"), (bob, b"bob's")]
    assert list(trees.get_trees("job-bob", [root])) == [(root, None)]
    ranges.clear()
    assert list(trees.get_blobs("no-such-run", ids)) == [(object_id, None) for object_id in ids]
    assert list(trees.get_blobs("job-bob", [ada])) == [(ada, None)]
    assert ranges == []


def test_a_batch_read_checks_the_hash_and_the_type_of_each_object(step_log) -> None:
    """One damaged object in a group stops the read at its place, from the buffer and from a pack."""
    trees = TreeStore(step_log)
    good, other = trees.put_blob("job-ada", b"good"), trees.put_blob("job-ada", b"other")
    step_log.put_object("job-ada", "e" * 64, encode_blob(b"changed"))
    root = trees.put_tree("job-ada", [])

    for _ in ("buffer", "pack"):
        read = trees.get_blobs("job-ada", [good, "e" * 64, other])
        assert next(read) == (good, b"good")
        with pytest.raises(ValueError, match="does not match"):
            next(read)
        with pytest.raises(ValueError, match="not a blob"):
            list(trees.get_blobs("job-ada", [root]))
        with pytest.raises(ValueError, match="not a tree"):
            list(trees.get_trees("job-ada", [good]))
        step_log.flush()


def test_a_batch_read_takes_the_buffer_first_and_only_its_own_run_sees_it(step_log, engine, ranges) -> None:
    """A group can mix flushed and buffered objects; another run of the account sees only the flushed ones."""
    trees = TreeStore(step_log)
    flushed = trees.put_blob("job-ada", b"flushed")
    step_log.flush()
    buffered = trees.put_blob("job-ada", b"buffered")
    trees.put_blob("job-ada", b"flushed")
    ids = [buffered, flushed]

    statements = _statements(engine)
    assert list(trees.get_blobs("job-ada", ids)) == [(buffered, b"buffered"), (flushed, b"flushed")]
    assert statements == []
    assert ranges == []
    assert list(trees.get_blobs("job-ada-2", ids)) == [(buffered, None), (flushed, b"flushed")]
    assert list(trees.get_blobs("job-bob", ids)) == [(buffered, None), (flushed, None)]


def test_a_batch_read_joins_near_ranges_of_one_pack_only(step_log, engine, ranges) -> None:
    """Near objects of one pack come in one GET; a wide gap and another pack each need one more."""
    trees = TreeStore(step_log)
    near = [trees.put_blob("job-ada", f"near {n}".encode()) for n in range(50)]
    trees.put_blob("job-ada", b"\0" * (step_log_store.READ_GAP_BYTES + 1))
    far = trees.put_blob("job-ada", b"far")
    step_log.flush()
    second = trees.put_blob("job-ada", b"second pack")
    step_log.flush()

    statements = _statements(engine)
    ids = [second, *reversed(near), far, near[0]]
    read = list(trees.get_blobs("job-ada", ids))

    assert [object_id for object_id, _ in read] == ids
    assert [data for _, data in read] == [trees.get_blob("job-ada", object_id) for object_id in ids]
    assert len(ranges) == 3 + len(ids)
    assert ranges[0][2] < 50 * 20
    assert len([sql for sql, _ in statements if "tree_objects" in sql]) == 1 + len(ids)


def test_a_joined_range_stays_within_the_window_with_unwanted_objects_between(step_log, ranges, monkeypatch) -> None:
    """The bytes between the wanted objects also load, so they count toward the limit of one GET."""
    trees = TreeStore(step_log)
    wanted = []
    for n in range(5):
        wanted.append(trees.put_blob("job-ada", bytes([n]) * 95))
        trees.put_blob("job-ada", bytes([n]) * 295)
    step_log.flush()
    monkeypatch.setattr(step_log_store, "READ_WINDOW_BYTES", 1000)

    assert [data for _, data in trees.get_blobs("job-ada", wanted)] == [bytes([n]) * 95 for n in range(5)]
    # Each GET holds as many objects as fit: 3 of 100 bytes with 2 gaps of 300 bytes, then the other 2.
    assert [length for _, _, length in ranges] == [900, 500]


def test_a_batch_read_limits_the_ids_of_a_query_and_the_bytes_of_a_window(
    step_log, engine, ranges, monkeypatch
) -> None:
    """No window holds more ids or bytes than the limits, except one object that is larger than the limit alone."""
    trees = TreeStore(step_log)
    small = [trees.put_blob("job-ada", bytes([n]) * 95) for n in range(20)]
    big = trees.put_blob("job-ada", b"b" * 5000)
    step_log.flush()
    statements = _statements(engine)

    monkeypatch.setattr(step_log_store, "READ_WINDOW_IDS", 7)
    assert len(list(trees.get_blobs("job-ada", small))) == 20
    assert max(binds for sql, binds in statements if "tree_objects" in sql) == 7 + 1
    assert [length for _, _, length in ranges] == [700, 700, 600]
    ranges.clear()

    monkeypatch.setattr(step_log_store, "READ_WINDOW_IDS", 1000)
    monkeypatch.setattr(step_log_store, "READ_WINDOW_BYTES", 450)
    ids = [*small[:6], big, *small[6:12]]
    read = trees.get_blobs("job-ada", ids)
    next(read)
    # Only the first window is loaded; the rest waits until the caller asks for it.
    assert [length for _, _, length in ranges] == [400]
    assert [object_id for object_id, _ in read] == ids[1:]
    assert [length for _, _, length in ranges] == [400, 200, 5005, 400, 200]


@pytest.mark.parametrize("moves", [1, 2])
def test_a_batch_read_looks_again_one_time_when_a_pack_is_gone(step_log, engine, tmp_path, monkeypatch, moves) -> None:
    """The compactor can move the rows and delete the old pack between the query and the GET.

    Args:
        step_log: The step log.
        engine: The test engine.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's patcher.
        moves: How many GETs in a row find that their pack just moved.
    """
    trees = TreeStore(step_log)
    ids = [trees.put_blob("job-ada", f"file {n}".encode()) for n in range(3)]
    step_log.flush()
    get = LocalObjectStore.get
    left = [moves]

    def moved(store: LocalObjectStore, key: str, offset: int = 0, length: int | None = None) -> bytes:
        """Move the pack to a new key just before its GET.

        Args:
            store: The object store.
            key: The pack key.
            offset: The first byte.
            length: The bytes to read; ``None`` reads to the end.

        Returns:
            The bytes of the range.
        """
        if left[0]:
            left[0] -= 1
            (tmp_path / "objects" / key).rename(tmp_path / "objects" / f"{key}-moved")
            with Session(engine) as session:
                session.execute(update(TreeObjectModel).values(pack_key=f"{key}-moved"))
                session.commit()
        return get(store, key, offset, length)

    monkeypatch.setattr(LocalObjectStore, "get", moved)

    if moves == 1:
        assert [data for _, data in trees.get_blobs("job-ada", ids)] == [b"file 0", b"file 1", b"file 2"]
    else:
        with pytest.raises(KeyError):
            list(trees.get_blobs("job-ada", ids))


def test_a_batch_read_locates_each_window_just_before_its_get(step_log, engine, ranges, monkeypatch) -> None:
    """A second window uses the rows as they are when the caller asks for it, not as they were at the start."""
    trees = TreeStore(step_log)
    ids = [trees.put_blob("job-ada", f"file {n}".encode()) for n in range(2)]
    step_log.flush()
    monkeypatch.setattr(step_log_store, "READ_WINDOW_BYTES", 1)
    read = trees.get_blobs("job-ada", ids)
    next(read)
    with Session(engine) as session:
        session.execute(update(TreeObjectModel).values(pack_key="new.pack"))
        session.commit()
    ranges.clear()

    with pytest.raises(KeyError):
        next(read)
    assert {key for key, _, _ in ranges} == {"new.pack"}
