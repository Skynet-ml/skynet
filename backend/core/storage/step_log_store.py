"""The agent step log: one commit per command and one per model response (SKY-710).

:meth:`StepLogStore.commit` only buffers the step and returns its id, so the
agent does not wait. A flusher thread collects all the worker's buffered
steps and tree objects for the flush window (or until the size cap), then
writes them as one pack object and records them in one Postgres
transaction. :meth:`StepLogStore.durable` is the barrier that outside
effects wait on.

Until its flush commits, a step or tree object is read from the buffer (the
LSM memtable), so the next box can mount a tree before it is durable. A tree
object in the buffer is visible only to the run that wrote it; after its
flush, every run of the same account can read it, and no other account.

Pack format, version 1: the step bodies and object bytes, back to back, then
a JSON manifest, then the manifest length as an 8-byte big-endian integer.
The manifest names every entry's offset and length and all step fields, so
:meth:`StepLogStore.recover` can rebuild the rows from the pack alone after a
crash between the PUT and the commit.

A run writes its whole repository after each command. With
``skip_recorded_objects``, a pack holds only the bytes that this store did not
record before, and its manifest names the others in ``references``. The
store's memory only suggests what to leave out. The transaction that records
the pack proves it: each reference needs a row of the run's current owner, or
nothing of the pack lands and the store writes a pack with all the bytes. So
each flush leaves the same object rows as with no skip, also when the run
changes its owner or a purge deletes the rows (SKY-733).

The fence: the flush locks each run's ``jobs`` row and keeps only the steps
whose ``execution_generation`` is still current. A stale step fails with
:class:`StepFenceError`, also when a row with its step id exists.
``durable`` raises it, and the agent's next commit at that generation raises
it one time; a commit after that is buffered and gets its own verdict at its
flush. The step id holds no generation, so the buffer and each verdict are
kept by step id and generation. The store keeps only the newest
``FENCE_VERDICT_MAX`` verdicts of a step and of an agent in memory. A kept
verdict is the step id, not an error: each raise makes a new error.

Shards (SKY-731): every read and write of the step tables goes to the run's
shard from :class:`~core.storage.shard_map.ShardMap`. A flush writes one
pack for each shard in its batch, and the manifest names the shard, so
recovery applies the pack there. The fence still locks the ``jobs`` rows on
the main database, and holds the locks until the shard transaction commits.
Each shard flushes on its own: a shard that fails keeps its entries and its
written pack, and the other shards still flush. The fence also checks the
shard: a step lands only on the shard that its run records, and the first
flush of an unrecorded run on the main database records ``main``. So a pod
with an old map never writes a run's steps to the wrong database.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import struct
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..config import settings
from .base import ObjectStore
from .models import AgentStepModel, ChatWorkspaceModel, JobModel, StoragePackModel, TreeObjectModel, chat_owner
from .shard_map import MAIN, ShardMap, UnroutableRunError

logger = logging.getLogger(__name__)

STEP_KINDS = frozenset({"command", "model"})
PACK_VERSION = 1
PACK_PREFIX = "packs"
# The byte_size of the row that the compactor's sweep inserts to claim an old flush pack with no row.
# An applied pack is never empty: it always holds its manifest.
CLAIM_BYTE_SIZE = 0
# A flush pack with no row is deleted only after this age. A flush keeps retrying the apply of its
# written pack while its pod lives, a job lease is 60 seconds, and a pod that restarts under its name
# applies its own packs at start. Seven days is far past all of them, so no apply is still in flight.
# A pod that comes back under a new name never applies its packs, so without this sweep their bytes,
# also those of a deleted account, would stay forever (SKY-733). An apply refuses a pack of this age
# itself: the sweep's claim row goes after the grace time, so it cannot keep a later apply out alone.
UNRECORDED_FLUSH_PACK_AGE_SECONDS = 7 * 24 * 3600.0
# The apply refuses a pack this much younger than the sweep's age, so clock skew between the applying
# pod and the compactor cannot let an apply record a pack that the sweep deletes.
SWEEP_AGE_MARGIN_SECONDS = 24 * 3600.0
_FOOTER = struct.Struct(">Q")
RUN_ID_MAX = 36
AGENT_ID_MAX = 64
WORKER_ID_MAX = 64
GRANT_LIST_ID_MAX = 64
SEQ_MAX = 2**31 - 1
# Each stale step of a flush adds one verdict for its step and one for its agent, also when the agent stops after it.
# A verdict is only a key and a step id: the two dicts keep about 0.4 KB for a stale step with a 60-character id.
FENCE_VERDICT_MAX = 10_000
# The recorded object ids that a store keeps, about 20 MB. Above it the store forgets all of them; a forgotten id
# costs one more upload.
RECORDED_OBJECTS_MAX = 100_000
# SQLite's default bind-variable limit since 3.32 (SKY-807); PostgreSQL's limit of 65,535 is higher.
SQL_PARAMS_MAX = 32_766
# A batch read holds one window of at most this many ids and stored bytes, so a 1 GB tree never loads whole.
# A single larger object gets a window of its own.
READ_WINDOW_IDS = 1000
READ_WINDOW_BYTES = 8 * 1024 * 1024
# Two ranges of one pack with at most this many unwanted bytes between them come in one GET: reading
# the gap costs less than one more round trip.
READ_GAP_BYTES = 64 * 1024
# A larger object does not go into the read cache: the many small files of a repository make the trips.
OBJECT_CACHE_ENTRY_MAX = 1024 * 1024
# What the key, the ids and the dict slot of one cached object use in memory, so many tiny files stay in the cap.
OBJECT_CACHE_ENTRY_OVERHEAD = 300
OBJECT_ID = re.compile(r"[0-9a-f]{64}")
_STEP_FIELDS = (
    "step_id",
    "run_id",
    "agent_id",
    "seq",
    "kind",
    "execution_generation",
    "grant_list_id",
    "tree_id",
)


class StepFenceError(RuntimeError):
    """A step failed at flush because its ``execution_generation`` is stale or its run records another shard."""

    def __init__(self, step_id: str) -> None:
        """Name the failed step in the error.

        Args:
            step_id: The id of the step that failed.
        """
        super().__init__(
            f"step {step_id} failed the fence: its execution_generation is stale or its run is on another shard"
        )
        self.step_id = step_id


class PackClaimedError(RuntimeError):
    """The compactor's sweep claimed a flush pack, or may delete it, before any store recorded it.

    None of the pack's steps landed.
    """

    def __init__(self, pack_key: str) -> None:
        """Name the claimed pack in the error.

        Args:
            pack_key: The key of the claimed pack.
        """
        super().__init__(
            f"pack {pack_key} was claimed by the sweep, or is past its age, before it was recorded;"
            " none of its steps landed"
        )
        self.pack_key = pack_key


class MissingReferenceError(RuntimeError):
    """A pack leaves out an object that has no row for the run's current owner; nothing of the pack landed."""


class ObjectTooLargeError(Exception):
    """A capped read refused a tree object that is longer than the cap."""

    def __init__(self, object_id: str, size: int) -> None:
        """Keep the length that the read compared to the cap.

        Args:
            object_id: The object's content hash.
            size: The length in bytes that the read compared to the cap: the stored length from
                ``StepLogStore.get_object``, and the file length without the blob header from
                ``TreeStore.get_blob``.
        """
        super().__init__(f"object {object_id} has {size} bytes, more than the cap")
        self.size = size


def step_id_for(run_id: str, agent_id: str, seq: int) -> str:
    """Return the id of a run's agent step; a retry of the same step gets the same id.

    Args:
        run_id: The job the step belongs to; it holds no ``:``.
        agent_id: The agent that commits the step.
        seq: The step's position in the agent's log.

    Returns:
        ``<run_id>:<agent_id>:<seq>``.
    """
    return f"{run_id}:{agent_id}:{seq}"


def _is_text_id(value: str) -> bool:
    """Return whether an id is printable ASCII.

    PostgreSQL text refuses a NUL, and the driver's UTF-8 encode fails on a
    lone surrogate.

    Args:
        value: The id.

    Returns:
        Whether the database takes the id as it is.
    """
    return value.isascii() and value.isprintable()


def _check_run_id(run_id: str) -> None:
    """Refuse a run id that the database or the step id would refuse.

    Args:
        run_id: The job id.

    Raises:
        ValueError: When the id is empty, too long, not printable ASCII, or holds a ``:``.
    """
    if not 0 < len(run_id) <= RUN_ID_MAX or not _is_text_id(run_id):
        raise ValueError(f"run_id is empty, too long or not printable ASCII: {run_id!r}")
    # With no ``:`` in the run id and only digits in seq, the first and last ``:`` split every step id one way.
    if ":" in run_id:
        raise ValueError(f"run_id must not hold a ':': {run_id!r}")


def _run_of(step_id: str) -> str:
    """Return the run id of a step id.

    Args:
        step_id: ``<run_id>:<agent_id>:<seq>``.

    Returns:
        The run id: the part before the first ``:``.
    """
    return step_id.split(":", 1)[0]


def _past_sweep_age(pack_key: str) -> bool:
    """Return whether a flush pack's key time is near the sweep's age, within ``SWEEP_AGE_MARGIN_SECONDS``.

    Args:
        pack_key: The pack key, ``packs/<worker>/<time>-<id>.pack``.

    Returns:
        ``False`` also for a key with no write time: the sweep never deletes such a pack.
    """
    try:
        written_ns = int(pack_key.rsplit("/", 1)[-1][:20])
    except ValueError:
        return False
    return time.time_ns() - written_ns >= int((UNRECORDED_FLUSH_PACK_AGE_SECONDS - SWEEP_AGE_MARGIN_SECONDS) * 1e9)


def _keep_verdict(verdicts: dict[Any, str], key: Any, step_id: str) -> None:
    """Keep a fence verdict as the newest one and drop the oldest one above ``FENCE_VERDICT_MAX``.

    Args:
        verdicts: The verdicts by key, oldest first.
        key: The key of the new verdict.
        step_id: The verdict: the id of the fenced step.
    """
    verdicts.pop(key, None)
    verdicts[key] = step_id
    if len(verdicts) > FENCE_VERDICT_MAX:
        del verdicts[next(iter(verdicts))]


def _bind_chunks(rows: list[Any], columns: int) -> list[list[Any]]:
    """Split rows into chunks whose bind variables stay within ``SQL_PARAMS_MAX``.

    Args:
        rows: The rows, or the values of an ``IN`` list.
        columns: The bind variables of one row.

    Returns:
        The chunks, in order.
    """
    size = SQL_PARAMS_MAX // columns
    return [rows[start : start + size] for start in range(0, len(rows), size)]


@dataclass(frozen=True)
class _Step:
    """One buffered step, its body still in memory."""

    step_id: str
    run_id: str
    agent_id: str
    seq: int
    kind: str
    execution_generation: int
    grant_list_id: str
    tree_id: str | None


@dataclass(frozen=True)
class _Object:
    """One buffered tree object."""

    run_id: str
    object_id: str


class _Waiter(threading.Event):
    """The durable barrier of one buffered step, with the fence verdict that its flush sets before it opens."""

    # On the waiter, not only in a dict by key: a retry of the same key can replace the dict entry first.
    # The value is the id of the fenced step; ``None`` means that the step passed the fence.
    failure: str | None = None
    # Set when the last flush of ``close`` failed: no flusher is left to open the waiter.
    closed: bool = False
    # Set when this pod's map cannot route the step's run: the step is dropped, with no retry.
    error: str | None = None
    # Set when the compactor's sweep claimed the step's pack before the flush recorded it.
    lost: bool = False


def _encode_body(body: dict[str, Any]) -> bytes:
    """Return the canonical JSON bytes of a step body.

    Args:
        body: The step body.

    Returns:
        UTF-8 JSON with sorted keys and no spaces.
    """
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _build_pack(
    worker_id: str, shard: str, batch: list[tuple[_Step | _Object, bytes]], recorded: set[tuple[str, str]]
) -> tuple[bytes, dict[str, Any]]:
    """Lay out a batch as one pack.

    Args:
        worker_id: The worker that writes the pack.
        shard: The shard that records the pack.
        batch: The buffered entries with their bytes, in commit order.
        recorded: The objects, by run and id, whose bytes the pack leaves out and whose ids it names.

    Returns:
        The pack bytes and its manifest.
    """
    parts: list[bytes] = []
    steps: list[dict[str, Any]] = []
    objects: list[dict[str, Any]] = []
    references: dict[str, list[str]] = {}
    offset = 0
    for item, data in batch:
        if isinstance(item, _Object) and (item.run_id, item.object_id) in recorded:
            references.setdefault(item.run_id, []).append(item.object_id)
            continue
        location = {"offset": offset, "length": len(data)}
        if isinstance(item, _Step):
            steps.append({**{name: getattr(item, name) for name in _STEP_FIELDS}, **location})
        else:
            objects.append({"run_id": item.run_id, "object_id": item.object_id, **location})
        parts.append(data)
        offset += len(data)
    manifest = {"version": PACK_VERSION, "worker_id": worker_id, "shard": shard, "steps": steps, "objects": objects}
    if references:
        manifest["references"] = references
    footer = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    return b"".join(parts) + footer + _FOOTER.pack(len(footer)), manifest


def _read_manifest(pack: bytes) -> dict[str, Any]:
    """Return the manifest at the end of a pack.

    Args:
        pack: The whole pack bytes.

    Returns:
        The manifest.
    """
    (length,) = _FOOTER.unpack(pack[-_FOOTER.size :])
    return json.loads(pack[-_FOOTER.size - length : -_FOOTER.size])


class StepLogStore:
    """One worker's pipelined step log over an object store and Postgres."""

    def __init__(
        self,
        engine: Engine,
        objects: ObjectStore,
        worker_id: str,
        *,
        flush_window_seconds: float | None = None,
        flush_max_bytes: int | None = None,
        shards: ShardMap | None = None,
        object_cache_bytes: int = 0,
    ) -> None:
        """Bind the store and start its flusher thread.

        Args:
            engine: Engine whose schema carries ``jobs``, ``agent_steps``,
                ``tree_objects`` and ``storage_packs``.
            objects: Where the packs go.
            worker_id: This worker's stable id; its packs go under
                ``packs/<worker_id>/`` so a restarted worker recovers its own.
            flush_window_seconds: The buffer window, above 0 and at most
                ``threading.TIMEOUT_MAX``; ``None`` reads the setting.
            flush_max_bytes: The buffer size cap, at least 1; ``None`` reads the setting.
            shards: The shard map over ``engine``; ``None`` reads ``STEP_LOG_SHARDS``,
                and :meth:`close` closes the shard engines that this store creates.
            object_cache_bytes: The memory for tree objects that this store wrote or read, so a
                run's next read of one needs no database or object store; ``0`` keeps none.

        Raises:
            ValueError: When ``worker_id`` is empty, too long, not printable
                ASCII, has a ``/``, or is ``.`` or ``..``; or when the window is
                not above 0 or is above ``threading.TIMEOUT_MAX``, or the size
                cap is below 1; or when the shard map is over another main engine.
            RuntimeError: When the map has no extra shard and a job records
                another shard: the worker must not start with a wrong map.
        """
        # ``.`` and ``..`` put packs outside ``packs/<worker_id>/``, where recovery never lists them.
        if (
            not 0 < len(worker_id) <= WORKER_ID_MAX
            or not _is_text_id(worker_id)
            or "/" in worker_id
            or worker_id in {".", ".."}
        ):
            raise ValueError(f"bad worker id: {worker_id!r}")
        window = settings.step_log_flush_window_seconds if flush_window_seconds is None else flush_window_seconds
        max_bytes = settings.step_log_flush_max_bytes if flush_max_bytes is None else flush_max_bytes
        # A window of 0 or less makes the flusher retry a failed flush with no wait. A wait above
        # ``TIMEOUT_MAX`` raises in the flusher thread and ends it, so no later commit lands.
        if not 0 < window <= threading.TIMEOUT_MAX or max_bytes < 1:
            raise ValueError(f"bad flush window or size cap: {window!r}, {max_bytes!r}")
        self._owns_shards = shards is None
        shards = ShardMap.from_settings(engine) if shards is None else shards
        if shards.main is not engine:
            raise ValueError("the shard map is over another main engine")
        try:
            shards.check()
        except Exception:
            if self._owns_shards:
                shards.dispose()
            raise
        self._engine = engine
        self._shards = shards
        self._objects = objects
        self._worker_id = worker_id
        self._window = window
        self._max_bytes = max_bytes
        self._cond = threading.Condition()
        self._flush_lock = threading.Lock()
        self._pending: list[tuple[_Step | _Object, bytes]] = []
        self._pending_bytes = 0
        self._first_at: float | None = None
        # By shard, a pack in the object store whose transaction failed: its key, size, manifest and batch.
        # Its entries stay in the memtable and its waiters stay open until a flush records it.
        self._unapplied: dict[str, tuple[str, int, dict[str, Any], list[tuple[_Step | _Object, bytes]]]] = {}
        # The memtable: buffered and in-flight entries by step id, then by generation, until their flush commits.
        self._steps: dict[str, dict[int, tuple[_Step, bytes]]] = {}
        # Keyed by run, so an unflushed object never reaches another account and each owner counts its own bytes.
        self._tree_objects: dict[tuple[str, str], bytes] = {}
        # The read cache. The id is the hash of the bytes, so an entry cannot go stale. The key keeps the run, so a
        # hit means that this run wrote the object or passed the owner check. It holds no pack location, because the
        # compactor moves objects, and no miss, because another run of the account can store the object later.
        self._object_cache: dict[tuple[str, str], bytes] = {}
        self._object_cache_bytes = 0
        self._object_cache_max = object_cache_bytes
        # Keyed by step id and generation: two generations of one step id get their own verdicts.
        self._waiters: dict[tuple[str, int], _Waiter] = {}
        # For a ``durable`` call that comes after the flush removed the step's waiter. Oldest first, with a cap.
        # A verdict is the step id, never an error object: each raise adds the frames of its callers to the error.
        self._failures: dict[tuple[str, int], str] = {}
        # Keyed by generation too: a verdict of an old generation does not fail a commit of the run's new generation.
        self._agent_failures: dict[tuple[str, str, int], str] = {}
        # Whether a pack leaves out the objects that this store recorded before. Only a run's own store sets it:
        # it is the one that writes the same files again and again.
        self.skip_recorded_objects = False
        # By run and id. Only a suggestion: a row can go, or the run can change its owner, so each apply checks.
        self._recorded_objects: set[tuple[str, str]] = set()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name=f"step-log-{worker_id}", daemon=True)
        self._thread.start()

    @property
    def shards(self) -> ShardMap:
        """Return the step log shard map that routes this store's reads and writes."""
        return self._shards

    def commit(
        self,
        *,
        run_id: str,
        agent_id: str,
        seq: int,
        kind: str,
        execution_generation: int,
        grant_list_id: str,
        body: dict[str, Any],
        tree_id: str | None = None,
    ) -> str:
        """Buffer one step and return its id at once, before the flush.

        Args:
            run_id: The job id; the shard key.
            agent_id: The agent that commits the step.
            seq: The step's position in the agent's log.
            kind: ``command`` or ``model``.
            execution_generation: The run generation the agent works under.
            grant_list_id: The grant list the step ran with.
            body: JSON body: the command and its output, or the model response.
            tree_id: The workspace tree after a command.

        Returns:
            The step id, the idempotency key: among current-generation
            commits, the first commit of an id wins. A retry with the same
            run, agent, ``seq`` and generation, while the first commit waits
            for its flush, returns the same id and changes nothing. A retry
            after that flush is buffered again: a stored row stays as it is,
            and a step that failed the fence gets a new verdict at the new
            flush. A commit of the same id at another generation is buffered
            on its own and gets its own verdict.

        Raises:
            StepFenceError: One time, on the first commit of this agent at
                this run and generation after one of its steps failed the
                fence. A commit after that is buffered and gets its own
                verdict at its flush.
            ValueError: When ``kind`` is unknown, a command has no tree id, an
                id is empty, longer than its column or not printable ASCII,
                ``run_id`` holds a ``:``, ``tree_id`` is not 64 lowercase hex
                characters, ``seq`` is not an ``int`` in the ``seq`` column, or
                ``execution_generation`` is not an ``int``.
        """
        # A row the database refuses would fail every later flush of the batch, so refuse it here.
        _check_run_id(run_id)
        if not 0 < len(agent_id) <= AGENT_ID_MAX or not 0 < len(grant_list_id) <= GRANT_LIST_ID_MAX:
            raise ValueError("agent_id or grant_list_id is too long or empty")
        if not _is_text_id(agent_id) or not _is_text_id(grant_list_id):
            raise ValueError("agent_id or grant_list_id is not printable ASCII")
        if type(seq) is not int or not 0 <= seq <= SEQ_MAX:
            raise ValueError(f"seq is not an int in 0..{SEQ_MAX}: {seq!r}")
        # ``True`` and ``1.0`` equal generation 1 at the fence, and the integer column refuses them.
        if type(execution_generation) is not int:
            raise ValueError(f"execution_generation is not an int: {execution_generation!r}")
        if tree_id is not None and not OBJECT_ID.fullmatch(tree_id):
            raise ValueError(f"tree_id is not 64 lowercase hex characters: {tree_id!r}")
        if kind not in STEP_KINDS:
            raise ValueError(f"unknown step kind: {kind!r}")
        if kind == "command" and tree_id is None:
            raise ValueError("a command step needs its new tree id")
        step_id = step_id_for(run_id, agent_id, seq)
        key = (step_id, execution_generation)
        data = _encode_body(body)
        with self._cond:
            failure = self._agent_failures.pop((run_id, agent_id, execution_generation), None)
            if failure is not None:
                raise StepFenceError(failure)
            if self._closed:
                raise RuntimeError("the step log is closed")
            versions = self._steps.setdefault(step_id, {})
            if execution_generation in versions:
                return step_id
            step = _Step(step_id, run_id, agent_id, seq, kind, execution_generation, grant_list_id, tree_id)
            # A new commit of a fenced step at the same generation gets a new verdict at its own flush.
            self._failures.pop(key, None)
            versions[execution_generation] = (step, data)
            self._waiters[key] = _Waiter()
            self._buffer(step, data)
        return step_id

    def put_object(self, run_id: str, object_id: str, data: bytes) -> None:
        """Buffer one content-addressed tree object for the next flush.

        Until the flush, only ``run_id`` reads the object; after it, every
        run of the same account can.

        Args:
            run_id: The job whose owner owns the object.
            object_id: The object's content hash.
            data: The stored object bytes.

        Raises:
            ValueError: When ``run_id`` is not a valid run id or
                ``object_id`` is not 64 lowercase hex characters.
            TypeError: When ``data`` is not exactly ``bytes``.
        """
        # As in ``commit``: an id the database refuses would fail every later flush of the batch.
        _check_run_id(run_id)
        if not OBJECT_ID.fullmatch(object_id):
            raise ValueError(f"object_id is not 64 lowercase hex characters: {object_id!r}")
        # Data the pack cannot hold would also fail every later flush. A ``bytearray`` can change
        # after the call, and then the buffered bytes no longer match the object id.
        if type(data) is not bytes:
            raise TypeError(f"data is not bytes: {type(data).__name__}")
        with self._cond:
            if self._closed:
                raise RuntimeError("the step log is closed")
            if (run_id, object_id) in self._tree_objects:
                return
            self._tree_objects[(run_id, object_id)] = data
            self._buffer(_Object(run_id, object_id), data)

    def _buffer(self, item: _Step | _Object, data: bytes) -> None:
        """Add an entry to the pending batch and wake the flusher; the caller holds the lock.

        Args:
            item: The step or object.
            data: Its bytes.
        """
        self._pending.append((item, data))
        self._pending_bytes += len(data)
        if self._first_at is None:
            self._first_at = time.monotonic()
        self._cond.notify_all()

    def durable(self, step_id: str, execution_generation: int, timeout: float | None = None) -> None:
        """Wait until the step's pack is in the object store and its row is committed.

        When the store holds no waiter and no verdict for the step at this
        generation, the database answers: the step is durable only when its
        row exists and the generation is still the job's current one. That is
        the case after a restart, and for a fence verdict that left the
        store's bounded memory; a fenced step with no row then gives
        ``KeyError``.

        Args:
            step_id: The id that :meth:`commit` returned.
            execution_generation: The generation the step was committed under.
            timeout: The most seconds to wait; ``None`` waits without limit.

        Raises:
            StepFenceError: When the step failed the fence, or its generation
                is no longer current.
            TimeoutError: When the flush does not commit in time.
            KeyError: When the store knows no such step and it has no row.
            UnroutableRunError: When the store holds nothing for the step and
                its run records a shard that this pod's map does not have.
            RuntimeError: When the last flush of :meth:`close` failed before
                the step was durable, the flush could not route the step's run
                to a shard on this pod, or the compactor's sweep deleted the
                step's pack before a flush recorded it.
        """
        key = (step_id, execution_generation)
        with self._cond:
            failure = self._failures.get(key)
            waiter = self._waiters.get(key)
        if failure is None and waiter is not None:
            if not waiter.wait(timeout):
                raise TimeoutError(f"step {step_id} is not durable yet")
            if waiter.closed:
                raise RuntimeError(f"the step log closed before step {step_id} was durable")
            if waiter.error is not None:
                raise RuntimeError(waiter.error)
            if waiter.lost:
                raise RuntimeError(f"the pack of step {step_id} was deleted before it was recorded")
            failure = waiter.failure
        elif failure is None:
            with self._shards.for_run(_run_of(step_id)) as session:
                row = session.get(AgentStepModel, step_id)
                if row is None:
                    raise KeyError(step_id)
                run_id = row.run_id
            with Session(self._engine) as session:
                current = session.scalar(
                    select(JobModel.execution_generation).where(JobModel.optimization_id == run_id)
                )
            if current != execution_generation:
                failure = step_id
        if failure is not None:
            raise StepFenceError(failure)

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        """Return one step with its body: the stored row first, else the buffer when it is not flushed yet.

        A retry of a stored step sits in the buffer until its flush; the
        stored row wins, so a reader always sees the first commit. With no
        row, the buffered entry of the highest generation wins.

        Args:
            step_id: The step id.

        Returns:
            The step fields and ``body``, or ``None`` when no live step has the id.
        """
        engine = self._shards.engine_for(_run_of(step_id))
        # Read the buffer before the row: the flush drops a step from the buffer only after its row commits.
        with self._cond:
            versions = self._steps.get(step_id)
            buffered = versions[max(versions)] if versions else None
        with Session(engine) as session:
            row = session.get(AgentStepModel, step_id)
            if row is not None:
                record = {name: getattr(row, name) for name in _STEP_FIELDS}
                location = (row.pack_key, row.pack_offset, row.pack_length)
        if row is not None:
            return {**record, "body": json.loads(self._objects.get(*location))}
        if buffered is None:
            return None
        step, data = buffered
        return {**{name: getattr(step, name) for name in _STEP_FIELDS}, "body": json.loads(data)}

    def get_object(self, run_id: str, object_id: str, max_bytes: int | None = None) -> bytes | None:
        """Return one tree object's stored bytes for a run, from the buffer or the read cache when they hold it.

        Before its flush, an object is visible only to the run that wrote it.
        After the flush, each run of the same account can read it. With ``max_bytes``, the length comes from
        the buffer, the read cache or the pack row first, and an object above the cap does not load from its pack.

        Args:
            run_id: The job that reads the object; its owner must own the object.
            object_id: The object's content hash.
            max_bytes: The most stored bytes to load; ``None`` loads the object at any size.

        Returns:
            The stored bytes, or ``None`` when the run is unknown or its owner
            does not have the object on any shard.

        Raises:
            ObjectTooLargeError: When the stored bytes are longer than ``max_bytes``.
            Exception: The first shard's error, when no shard that answered has
                the object: a down shard can hold it, so it is not a miss.
        """
        with self._cond:
            buffered = self._tree_objects.get((run_id, object_id))
            if buffered is None:
                buffered = self._object_cache.get((run_id, object_id))
        if buffered is not None:
            if max_bytes is not None and len(buffered) > max_bytes:
                raise ObjectTooLargeError(object_id, len(buffered))
            return buffered
        location = self._object_location(run_id, object_id)
        if location is None:
            return None
        if max_bytes is not None and location[2] > max_bytes:
            raise ObjectTooLargeError(object_id, location[2])
        data = self._objects.get(*location)
        with self._cond:
            self._cache_object(run_id, object_id, data)
        return data

    def _cache_object(self, run_id: str, object_id: str, data: bytes) -> None:
        """Keep an object in the read cache when it fits and matches its id; the caller holds the lock.

        Args:
            run_id: The run that wrote or read the object.
            object_id: The object's content hash.
            data: The stored bytes.
        """
        key = (run_id, object_id)
        size = len(data) + OBJECT_CACHE_ENTRY_OVERHEAD
        # A full cache evicts nothing. Each read walks the whole tree, so with a repository above the cap an LRU
        # would evict exactly the files that the next walk reads first.
        if (
            len(data) > OBJECT_CACHE_ENTRY_MAX
            or self._object_cache_bytes + size > self._object_cache_max
            or key in self._object_cache
            # A damaged read must not stay: the next read of the object goes to the pack again.
            or hashlib.sha256(data).hexdigest() != object_id
        ):
            return
        self._object_cache[key] = data
        self._object_cache_bytes += size

    def get_objects(self, run_id: str, object_ids: Iterable[str]) -> Iterator[tuple[str, bytes | None]]:
        """Yield many tree objects' stored bytes for a run, in the order of the ids, with few queries and GETs.

        Each object follows the rules of :meth:`get_object`. The read goes in windows, and only one window
        is in memory. Each window is located just before its GETs, so a slow reader does not use a location
        that the compactor retired long ago.

        Args:
            run_id: The job that reads the objects; its owner must own each object.
            object_ids: The objects' content hashes; an id can come more than once.

        Yields:
            Each id with its stored bytes, or with ``None`` when the run is unknown or its owner does not have
            the object on any shard.

        Raises:
            Exception: The first shard's error, when an object is on no shard that answered.
        """
        ids = iter(object_ids)
        waiting: list[str] = []
        while True:
            waiting.extend(islice(ids, READ_WINDOW_IDS - len(waiting)))
            if not waiting:
                return
            count, stored = self._read_window(run_id, waiting)
            last_use = {object_id: place for place, object_id in enumerate(waiting[:count])}
            for place, object_id in enumerate(waiting[:count]):
                # The store drops each object at its last use, so a large one is not in memory two times.
                take = stored.pop if last_use[object_id] == place else stored.get
                yield object_id, take(object_id, None)
            del waiting[:count]

    def _read_window(self, run_id: str, object_ids: list[str]) -> tuple[int, dict[str, bytes]]:
        """Read the first ids that fit in ``READ_WINDOW_BYTES``, and always at least one.

        Args:
            run_id: The job that reads the objects.
            object_ids: The ids to read, at most ``READ_WINDOW_IDS``.

        Returns:
            How many of the ids the window covers, and the stored bytes by id; a missing object has no entry.

        Raises:
            Exception: The first shard's error, when an object is on no shard that answered.
            KeyError: When a pack is gone also after a second look at the locations.
        """
        with self._cond:
            buffered = {
                object_id: held[run_id, object_id]
                for held in (self._object_cache, self._tree_objects)
                for object_id in object_ids
                if (run_id, object_id) in held
            }
        flushed = [object_id for object_id in dict.fromkeys(object_ids) if object_id not in buffered]
        locations = self._object_locations(run_id, flushed) if flushed else {}
        lengths = {object_id: location[2] for object_id, location in locations.items()}
        lengths.update((object_id, len(data)) for object_id, data in buffered.items())
        window: set[str] = set()
        count = size = 0
        for object_id in object_ids:
            if object_id not in window:
                size += lengths.get(object_id, 0)
                if window and size > READ_WINDOW_BYTES:
                    break
                window.add(object_id)
            count += 1
        stored = {object_id: data for object_id, data in buffered.items() if object_id in window}
        wanted = {object_id: location for object_id, location in locations.items() if object_id in window}
        try:
            stored.update(self._read_locations(wanted))
        except KeyError:
            # The compactor moved the rows and deleted the old pack after the query, so the rows name the new pack.
            stored.update(self._read_locations(self._object_locations(run_id, list(wanted))))
        with self._cond:
            for object_id in wanted:
                if object_id in stored:
                    self._cache_object(run_id, object_id, stored[object_id])
        return count, stored

    def _read_locations(self, locations: dict[str, tuple[str, int, int]]) -> dict[str, bytes]:
        """Read objects from their packs, with one GET for the near ranges of one pack.

        Args:
            locations: The pack key, offset and length of each object id.

        Returns:
            The stored bytes by id.

        Raises:
            KeyError: When a pack is gone.
        """
        ranges: list[tuple[str, int, int, list[str]]] = []
        for object_id, (key, offset, length) in sorted(locations.items(), key=lambda item: item[1]):
            end = offset + length
            if ranges:
                last_key, start, last_end, members = ranges[-1]
                if key == last_key and offset - last_end <= READ_GAP_BYTES and end - start <= READ_WINDOW_BYTES:
                    ranges[-1] = (key, start, max(end, last_end), members)
                    members.append(object_id)
                    continue
            ranges.append((key, offset, end, [object_id]))
        stored: dict[str, bytes] = {}
        for key, start, end, members in ranges:
            data = self._objects.get(key, start, end - start)
            for object_id in members:
                _, offset, length = locations[object_id]
                stored[object_id] = data[offset - start : offset - start + length]
            # Two ranges must not be in memory at the same time.
            del data
        return stored

    def _object_location(self, run_id: str, object_id: str) -> tuple[str, int, int] | None:
        """Return where a flushed tree object of the run's owner lies in its pack.

        Args:
            run_id: The job that reads the object.
            object_id: The object's content hash.

        Returns:
            The pack key, offset and length, or ``None`` when the run is unknown or its owner does not have
            the object on any shard.

        Raises:
            Exception: The first shard's error, when no shard that answered has the object.
        """
        return self._object_locations(run_id, [object_id]).get(object_id)

    def _object_locations(self, run_id: str, object_ids: list[str]) -> dict[str, tuple[str, int, int]]:
        """Return where flushed tree objects of the run's owner lie in their packs.

        Args:
            run_id: The job that reads the objects.
            object_ids: The objects' content hashes, each one time; the caller limits their number.

        Returns:
            The pack key, offset and length by id. An id has no entry when the run is unknown or its owner does
            not have the object on any shard.

        Raises:
            Exception: The first shard's error, when no shard that answered has one of the objects.
        """
        # The same ``or ""`` as the flush, so a job without a username reads what the flush stored for it.
        with Session(self._engine) as session:
            owner = session.scalar(
                select(func.coalesce(JobModel.username, "")).where(JobModel.optimization_id == run_id)
            )
            if owner is None and session.get(ChatWorkspaceModel, run_id) is not None:
                owner = chat_owner(run_id)
        if owner is None:
            return {}
        # The run's own shard first; another run of the account can have stored the object on another shard.
        first = self._shards.shard_of(run_id)
        errors: list[Exception] = []
        found: dict[str, tuple[str, int, int]] = {}
        missing = object_ids
        for name in (first, *(name for name in self._shards.names() if name != first)):
            try:
                with Session(self._shards.engine(name)) as session:
                    rows = session.execute(
                        select(
                            TreeObjectModel.object_id,
                            TreeObjectModel.pack_key,
                            TreeObjectModel.pack_offset,
                            TreeObjectModel.pack_length,
                        ).where(TreeObjectModel.object_id.in_(missing), TreeObjectModel.username == owner)
                    ).all()
            except Exception as error:
                # Another shard can still have the objects, so a down shard does not stop the read.
                logger.warning("step log shard %s did not answer a tree object read", name, exc_info=True)
                errors.append(error)
                continue
            found.update((object_id, (key, offset, length)) for object_id, key, offset, length in rows)
            missing = [object_id for object_id in missing if object_id not in found]
            if not missing:
                return found
        if errors:
            raise errors[0]
        return found

    def flush(self) -> None:
        """Write the pending batch now: for each shard in it, one pack PUT, then one transaction.

        Each shard flushes on its own, so a failed shard does not stop the
        others. When a shard's PUT fails, its entries go back to the front of
        the buffer. When its transaction fails after the PUT, the store keeps
        the written pack. The next flush records the kept pack first, with no
        new PUT, and until then writes no new pack for that shard.

        Each run is routed on its own. When the lookup of a run's shard fails,
        that run's entries go back to the buffer. Only when the run records a
        shard that this pod's map does not have (:class:`UnroutableRunError`)
        are its entries dropped and its waiters failed, so they do not fail
        every later flush.

        Raises:
            Exception: The first error, after every shard that could flush flushed.
        """
        with self._flush_lock:
            with self._cond:
                batch, first_at = self._pending, self._first_at
                self._pending, self._pending_bytes, self._first_at = [], 0, None
                kept = sorted(self._unapplied)
            if not batch and not kept:
                return
            groups, retry, unroutable, errors = self._by_shard(batch)
            self._requeue(retry, first_at)
            if unroutable:
                logger.error("step log flush dropped %d entries that have no shard on this pod", len(unroutable))
                self._settle(unroutable, [], error="the step's run has no step log shard on this pod")
            for shard in sorted({*groups, *kept}):
                try:
                    self._flush_shard(shard, groups.get(shard, []), first_at)
                except Exception as error:
                    errors.append(error)
            for error in errors[1:]:
                logger.error("step log flush failed on another shard", exc_info=error)
            if errors:
                raise errors[0]

    def _flush_shard(self, shard: str, entries: list[tuple[_Step | _Object, bytes]], first_at: float | None) -> None:
        """Record the shard's kept pack, then write and record one pack of its new entries.

        Args:
            shard: The shard name.
            entries: The shard's new entries, in commit order.
            first_at: When the oldest buffered entry of the batch was buffered.
        """
        with self._cond:
            kept = self._unapplied.get(shard)
        if kept is not None:
            key, size, manifest, batch = kept
            lost = False
            try:
                _, stale = self._apply(shard, key, size, manifest)
            except PackClaimedError:
                # A retry near UNRECORDED_FLUSH_PACK_AGE_SECONDS: the sweep deletes the bytes, so the
                # batch's waiters fail rather than wait for a pack that no retry can record. Its
                # objects go into the next pack.
                logger.exception("Flush pack %s was claimed by the sweep before it was recorded", key)
                lost, stale = True, []
            except MissingReferenceError:
                # The bytes are still in the buffer: the new pack below holds the whole kept batch too.
                self._recorded_objects.clear()
                with self._cond:
                    del self._unapplied[shard]
                self._flush_shard(shard, batch + entries, first_at)
                return
            except Exception:
                # A new pack of the same batch on each retry makes the PUT bytes grow with each failed window.
                self._requeue(entries, first_at)
                raise
            with self._cond:
                del self._unapplied[shard]
            if lost:
                # The settle drops the later steps of the lost agents from the buffer, so the shard's new entries
                # go back there first. This flush then takes back what is left of them and the batch's objects.
                mine = {id(entry) for entry in batch + entries}
                self._requeue(entries, first_at)
                self._settle(batch, stale, lost=True)
                with self._cond:
                    entries = [entry for entry in self._pending if id(entry) in mine]
                    self._pending = [entry for entry in self._pending if id(entry) not in mine]
                    self._pending_bytes = sum(len(data) for _, data in self._pending)
                    if not self._pending:
                        self._first_at = None
            else:
                self._settle(batch, stale)
        if not entries:
            return
        try:
            pack, manifest = _build_pack(self._worker_id, shard, entries, self._recorded_objects)
            key = f"{PACK_PREFIX}/{self._worker_id}/{time.time_ns():020d}-{uuid4().hex}.pack"
            self._objects.put(key, pack)
        except Exception:
            self._requeue(entries, first_at)
            raise
        try:
            _, stale = self._apply(shard, key, len(pack), manifest)
        except MissingReferenceError:
            # With nothing recorded, the next pack has no reference, so this happens at most one time.
            self._recorded_objects.clear()
            self._flush_shard(shard, entries, first_at)
            return
        except Exception:
            with self._cond:
                self._unapplied[shard] = (key, len(pack), manifest, entries)
            raise
        self._settle(entries, stale)

    def _by_shard(
        self, batch: list[tuple[_Step | _Object, bytes]]
    ) -> tuple[
        dict[str, list[tuple[_Step | _Object, bytes]]],
        list[tuple[_Step | _Object, bytes]],
        list[tuple[_Step | _Object, bytes]],
        list[Exception],
    ]:
        """Split a batch by the shard of each entry's run, in commit order inside each shard.

        Args:
            batch: The buffered entries with their bytes.

        Returns:
            The entries by shard; the entries to try again, whose shard lookup
            failed; the entries whose run this pod's map cannot route; and one
            error for each run that was not routed.
        """
        routes: dict[str, str | Exception] = {}
        groups: dict[str, list[tuple[_Step | _Object, bytes]]] = {}
        retry: list[tuple[_Step | _Object, bytes]] = []
        unroutable: list[tuple[_Step | _Object, bytes]] = []
        errors: list[Exception] = []
        for item, data in batch:
            route = routes.get(item.run_id)
            if route is None:
                try:
                    route = self._shards.shard_of(item.run_id)
                except Exception as error:
                    route = error
                    errors.append(error)
                routes[item.run_id] = route
            if isinstance(route, str):
                groups.setdefault(route, []).append((item, data))
            # A shard that this pod's map does not have stays so until a deploy: a retry would fail each flush and
            # hang each waiter. Any other error can pass, so its entries wait for the next flush.
            elif isinstance(route, UnroutableRunError):
                unroutable.append((item, data))
            else:
                retry.append((item, data))
        return groups, retry, unroutable, errors

    def _requeue(self, entries: list[tuple[_Step | _Object, bytes]], first_at: float | None) -> None:
        """Put entries that no pack recorded back at the front of the buffer, and wake the flusher.

        Args:
            entries: The entries, in commit order.
            first_at: When the oldest of them was buffered; ``None`` starts a new window now.
        """
        with self._cond:
            if entries:
                self._pending = entries + self._pending
                self._pending_bytes += sum(len(data) for _, data in entries)
                # A kept pack's batch has no buffer time. Without a deadline the flusher would never try it again.
                self._first_at = time.monotonic() if first_at is None else first_at
            # An outside flush took the batch while the flusher slept on an empty buffer with no deadline.
            self._cond.notify_all()

    def _settle(
        self,
        batch: list[tuple[_Step | _Object, bytes]],
        stale: list[dict[str, Any]],
        error: str | None = None,
        lost: bool = False,
    ) -> None:
        """Drop a recorded batch from the buffer and open its waiters with their fence verdicts.

        When the pack is lost, each agent of the batch gets a verdict, and its pending steps leave the
        buffer with a fence verdict: a later step can name a tree whose objects were in the lost pack.
        The batch's objects go back to the front of the buffer, so the next pack records them: a later
        step of another agent can name them, also after its own ``put_object`` skipped them as buffered.

        Args:
            batch: The entries of the recorded pack.
            stale: The manifest entries of the batch's steps that did not land.
            error: The reason when the batch is dropped with no pack; each waiter raises it.
            lost: Whether the sweep claimed the pack first, so every waiter opens with an error.
        """
        with self._cond:
            # The batch's waiters read their verdict here: the cap of ``_failures`` can remove one of this flush.
            verdicts: dict[tuple[str, int], str] = {}
            for entry in stale:
                step_key = (entry["step_id"], entry["execution_generation"])
                verdicts[step_key] = entry["step_id"]
                _keep_verdict(self._failures, step_key, entry["step_id"])
                agent_key = (entry["run_id"], entry["agent_id"], entry["execution_generation"])
                _keep_verdict(self._agent_failures, agent_key, entry["step_id"])
            dropped: list[tuple[_Step | _Object, bytes]] = []
            if lost:
                lost_agents: dict[tuple[str, str, int], str] = {}
                for item, _ in batch:
                    if isinstance(item, _Step):
                        lost_agents.setdefault((item.run_id, item.agent_id, item.execution_generation), item.step_id)
                for agent_key, step_id in lost_agents.items():
                    _keep_verdict(self._agent_failures, agent_key, step_id)
                # Under the same lock as the verdicts, so no later step of a lost agent stays in the buffer.
                kept = [entry for entry in batch if isinstance(entry[0], _Object)]
                for entry in self._pending:
                    item = entry[0]
                    if (
                        isinstance(item, _Step)
                        and (item.run_id, item.agent_id, item.execution_generation) in lost_agents
                    ):
                        dropped.append(entry)
                        step_key = (item.step_id, item.execution_generation)
                        verdicts[step_key] = item.step_id
                        _keep_verdict(self._failures, step_key, item.step_id)
                    else:
                        kept.append(entry)
                self._pending = kept
                self._pending_bytes = sum(len(data) for _, data in kept)
                if not kept:
                    self._first_at = None
                elif self._first_at is None:
                    self._first_at = time.monotonic()
            for item, _ in batch + dropped:
                if isinstance(item, _Object):
                    # A lost batch's objects are in the buffer again, so reads still find them there.
                    if not lost:
                        data = self._tree_objects.pop((item.run_id, item.object_id), None)
                        if data is not None and error is None:
                            self._cache_object(item.run_id, item.object_id, data)
                    continue
                versions = self._steps.get(item.step_id)
                if versions is not None:
                    versions.pop(item.execution_generation, None)
                    if not versions:
                        del self._steps[item.step_id]
                step_key = (item.step_id, item.execution_generation)
                waiter = self._waiters.pop(step_key, None)
                if waiter is not None:
                    waiter.failure = verdicts.get(step_key)
                    waiter.error = error
                    waiter.lost = lost and step_key not in verdicts
                    waiter.set()

    def recover(self) -> int:
        """Apply this worker's packs that a crash left without their Postgres transaction.

        A recovered step still passes the fence: it lands only when its
        generation is current. Each pack goes to the shard its manifest names.
        A shard that fails keeps its packs for the next recovery; the other
        shards still recover.

        Returns:
            The number of packs that this call applied; a pack that another
            store applied first does not count.

        Raises:
            Exception: The first shard's error, after every other shard recovered.
        """
        with self._flush_lock:
            recorded: set[str] = set()
            failed: dict[str, Exception] = {}
            for name in self._shards.names():
                try:
                    with Session(self._shards.engine(name)) as session:
                        recorded.update(
                            session.scalars(
                                select(StoragePackModel.pack_key).where(StoragePackModel.worker_id == self._worker_id)
                            )
                        )
                except Exception as error:
                    failed[name] = error
            applied = 0
            for key in self._objects.list(f"{PACK_PREFIX}/{self._worker_id}/"):
                if key in recorded:
                    continue
                try:
                    pack = self._objects.get(key)
                except KeyError:
                    # The compactor's sweep claimed and deleted the pack after the list. A late apply of
                    # the pack is refused by its claim row, and after the row goes by the pack's age.
                    continue
                manifest = _read_manifest(pack)
                # A pack from before the shard map has no shard: it was the main database's.
                shard = manifest.get("shard", MAIN)
                if shard in failed:
                    continue
                try:
                    claimed, _ = self._apply(shard, key, len(pack), manifest)
                except PackClaimedError:
                    # The sweep claimed the pack after the list; the claim row keeps its steps out.
                    continue
                except MissingReferenceError:
                    # Its bytes died with the crashed process, as for a crash before the PUT: no step of the pack was
                    # durable, so the run continues from its last committed step.
                    logger.warning("Flush pack %s names an object that its owner does not have; it is skipped", key)
                    continue
                except Exception as error:
                    failed[shard] = error
                    continue
                applied += claimed
            if failed:
                raise next(iter(failed.values()))
            return applied

    def close(self) -> None:
        """Stop the flusher thread, then flush what is left.

        When that last flush fails, each open waiter opens with an error,
        because no flusher is left to retry.
        """
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        self._thread.join()
        try:
            self.flush()
        except Exception:
            with self._cond:
                for waiter in self._waiters.values():
                    waiter.closed = True
                    waiter.set()
            raise
        finally:
            if self._owns_shards:
                self._shards.dispose()

    def _apply(
        self, shard: str, pack_key: str, byte_size: int, manifest: dict[str, Any]
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Record one pack's steps and objects in one shard transaction, behind the fence.

        The ``storage_packs`` row makes the apply happen once: a second apply
        of the same pack, by recovery or a retry, finds the row and stops.
        A row that the compactor's sweep inserted to claim the pack is not an
        apply: none of the pack's entries got a row.
        The fence comes first: a step whose generation is not the job's
        current one fails, also when a row with its id exists. A current step
        whose id has a row is done and not inserted again, so the first
        commit of a step id wins.

        The ``jobs`` row locks are on the main database. For another shard
        they are held until the shard transaction ends, so a generation bump
        waits for the shard commit. On another shard the main transaction
        only reads, so no two-phase commit is needed. A step whose run records
        another shard fails the fence, so it never lands on this one.

        When an entry gets no row (a stale step, a step or object that
        already has a row, or an object of a job that is gone), the pack
        gets ``needs_rewrite``, so the compactor drops the entry's bytes.

        Args:
            shard: The shard that records the pack.
            pack_key: The pack's object key.
            byte_size: The pack's size.
            manifest: The pack's manifest.

        Returns:
            Whether this call claimed and applied the pack, and the manifest
            entries of the steps that did not land through this pack. When
            this call applied the pack, those are the steps that failed the
            fence. When another store applied it first, those are the steps
            with a stale generation and the current steps with no row: the
            other store fenced them.

        Raises:
            PackClaimedError: When the row is the sweep's claim, so no store
                applied the pack, or when no store applied the flush pack
                before it came within ``SWEEP_AGE_MARGIN_SECONDS`` of
                ``UNRECORDED_FLUSH_PACK_AGE_SECONDS``.
            MissingReferenceError: When a run's current owner has no row on this
                shard for an object that the pack leaves out.
        """
        engine = self._shards.engine(shard)
        steps, objects = manifest["steps"], manifest["objects"]
        run_ids = sorted({entry["run_id"] for entry in steps + objects} | manifest.get("references", {}).keys())
        if engine is self._engine:
            with Session(self._engine) as session:
                jobs = _fence_shard(session, _lock_jobs(session, run_ids), shard)
                jobs |= _lock_chats(session, [run_id for run_id in run_ids if run_id not in jobs])
                return self._record(session, jobs, pack_key, byte_size, manifest)
        with Session(engine) as shard_session:
            # The shard connection comes before the ``jobs`` locks: a shard that does not answer holds no lock.
            # Each apply takes the shard connection first and then the main one, so two applies cannot wait on each other.
            shard_session.connection()
            with Session(self._engine) as session:
                jobs = _fence_shard(session, _lock_jobs(session, run_ids), shard)
                result = self._record(shard_session, jobs, pack_key, byte_size, manifest)
                session.commit()
        return result

    def _record(
        self, session: Session, jobs: dict[str, Any], pack_key: str, byte_size: int, manifest: dict[str, Any]
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Claim the pack and insert its current steps and owned objects, then commit.

        Args:
            session: A session on the pack's shard.
            jobs: The locked ``jobs`` rows of the pack's runs, by run id.
            pack_key: The pack's object key.
            byte_size: The pack's size.
            manifest: The pack's manifest.

        Returns:
            The same as :meth:`_apply`.
        """
        dialect = session.get_bind().dialect.name
        insert = postgres_insert if dialect == "postgresql" else sqlite_insert
        now = datetime.now(UTC)
        steps, objects = manifest["steps"], manifest["objects"]
        claimed = session.execute(
            insert(StoragePackModel)
            .values(pack_key=pack_key, worker_id=manifest["worker_id"], byte_size=byte_size, created_at=now)
            .on_conflict_do_nothing()
        ).rowcount
        ids = [entry["step_id"] for entry in steps]
        stored = {
            step_id
            for chunk in _bind_chunks(ids, 1)
            for step_id in session.scalars(select(AgentStepModel.step_id).where(AgentStepModel.step_id.in_(chunk)))
        }
        current = {(job.optimization_id, job.execution_generation) for job in jobs.values()}
        fresh, stale = [], []
        for entry in steps:
            if (entry["run_id"], entry["execution_generation"]) not in current:
                stale.append(entry)
            # A current step with a row is a retry of an applied step: it is done.
            elif entry["step_id"] not in stored:
                fresh.append(entry)
        # Checked after the insert, so a wait on the job locks cannot make the check stale. The sweep's
        # claim row goes after the grace time; then only this age keeps an apply of a deleted pack out.
        if claimed and pack_key.startswith(f"{PACK_PREFIX}/") and _past_sweep_age(pack_key):
            session.rollback()
            raise PackClaimedError(pack_key)
        if not claimed:
            row_size = session.scalar(select(StoragePackModel.byte_size).where(StoragePackModel.pack_key == pack_key))
            session.rollback()
            if row_size == CLAIM_BYTE_SIZE:
                raise PackClaimedError(pack_key)
            # Another store applied this pack and inserted every current step that had no row then,
            # so a current step with no row now failed its fence.
            return False, stale + fresh
        step_rows = [
            {
                **{name: entry[name] for name in _STEP_FIELDS},
                "pack_key": pack_key,
                "pack_offset": entry["offset"],
                "pack_length": entry["length"],
                "created_at": now,
            }
            for entry in fresh
        ]
        # One multi-row INSERT of a large batch passes SQLite's bind limit and fails on every retry (SKY-807).
        # The chunks share the session's one transaction, so the batch still lands whole or not at all.
        landed_steps = 0
        if step_rows:
            for chunk in _bind_chunks(step_rows, len(step_rows[0])):
                landed_steps += session.execute(insert(AgentStepModel).values(chunk).on_conflict_do_nothing()).rowcount
        owned = {
            (jobs[entry["run_id"]].username or "", entry["object_id"]): entry
            for entry in objects
            if entry["run_id"] in jobs
        }
        # Flushes of other runs of the account share these keys; sorted rows give each flush one lock order.
        object_rows = [
            {
                "username": username,
                "object_id": object_id,
                "byte_size": entry["length"],
                "pack_key": pack_key,
                "pack_offset": entry["offset"],
                "pack_length": entry["length"],
                "created_at": now,
            }
            for (username, object_id), entry in sorted(owned.items())
        ]
        landed_objects = 0
        if object_rows:
            for chunk in _bind_chunks(object_rows, len(object_rows[0])):
                landed_objects += session.execute(
                    insert(TreeObjectModel).values(chunk).on_conflict_do_nothing()
                ).rowcount
        if landed_steps < len(steps) or landed_objects < len(objects):
            # No row points at those bytes. A pack over half the merge target is a candidate only with
            # the mark, so without it the bytes of a deleted account could stay forever (SKY-733). This
            # includes a duplicate object: the purge marks only the pack of its first copy's row.
            session.execute(
                update(StoragePackModel).where(StoragePackModel.pack_key == pack_key).values(needs_rewrite=True)
            )
        if not self._has_references(session, jobs, manifest):
            session.rollback()
            raise MissingReferenceError(f"pack {pack_key} leaves out an object that its owner does not have")
        session.commit()
        if self.skip_recorded_objects:
            self._recorded_objects.update(
                (entry["run_id"], entry["object_id"]) for entry in objects if entry["run_id"] in jobs
            )
            if len(self._recorded_objects) > RECORDED_OBJECTS_MAX:
                self._recorded_objects.clear()
        return True, stale

    @staticmethod
    def _has_references(session: Session, jobs: dict[str, Any], manifest: dict[str, Any]) -> bool:
        """Return whether each object that the pack leaves out has a row of its run's current owner, and lock the rows.

        The ``jobs`` locks fix the owner until the commit. A run that is gone gets no object rows with its bytes
        either, so its references do not count.

        Args:
            session: The apply's session on the pack's shard.
            jobs: The locked ``jobs`` rows of the pack's runs, by run id.
            manifest: The pack's manifest.

        Returns:
            Whether no row is missing.
        """
        owned: dict[str, set[str]] = {}
        for run_id, object_ids in manifest.get("references", {}).items():
            if run_id in jobs:
                owned.setdefault(jobs[run_id].username or "", set()).update(object_ids)
        for username, object_ids in owned.items():
            for chunk in _bind_chunks(sorted(object_ids), 2):
                # KEY SHARE stops a delete until the commit and lets the compactor move the row. A row that a purge
                # deletes now is skipped and so counts as missing. The apply never waits here and takes no lock after
                # it, so it cannot deadlock with the purge.
                rows = (
                    select(TreeObjectModel.object_id)
                    .where(TreeObjectModel.username == username, TreeObjectModel.object_id.in_(chunk))
                    .with_for_update(read=True, key_share=True, skip_locked=True)
                    .subquery()
                )
                if session.scalar(select(func.count()).select_from(rows)) != len(chunk):
                    return False
        return True

    def _due(self) -> bool:
        """Return whether a flush must run now; the caller holds the lock."""
        # With no new commit, the kept pack's waiters would wait for a flush that never starts.
        if self._unapplied:
            return True
        if not self._pending or self._first_at is None:
            return False
        return self._pending_bytes >= self._max_bytes or time.monotonic() - self._first_at >= self._window

    def _wait_seconds(self) -> float | None:
        """Return how long the flusher may sleep; the caller holds the lock."""
        if self._first_at is None:
            return None
        return max(0.0, self._first_at + self._window - time.monotonic())

    def _run(self) -> None:
        """Flush each batch when its window ends or it reaches the size cap, until close.

        A failed flush tries again after the window. A failure with a new error
        cause logs the full error; each repeat of the same cause logs one line
        with only the error type and the count, because the error text can
        hold row data.
        """
        failures, failed_as = 0, None
        while True:
            with self._cond:
                while not self._closed and not self._due():
                    self._cond.wait(self._wait_seconds())
                if self._closed:
                    return
            try:
                self.flush()
                failures, failed_as = 0, None
            except Exception as error:
                # A retry can get past the first cause and fail on a new one, whose trace the log must show.
                # SQLAlchemy wraps most driver errors in one type, and one driver type covers many failures
                # ("too many SQL variables" and "database is locked" are both sqlite3.OperationalError).
                # So the cause also holds the driver error type and code (``orig``); none of them holds row data.
                orig = getattr(error, "orig", None)
                code = (
                    getattr(orig, "sqlite_errorcode", None)
                    or getattr(orig, "sqlstate", None)
                    or getattr(orig, "pgcode", None)
                )
                cause = (type(error), type(orig), code)
                if cause != failed_as:
                    failures, failed_as = 1, cause
                    logger.exception("step log flush failed; it tries again after the window")
                else:
                    failures += 1
                    logger.warning(
                        "step log flush failed %d times in a row (%s); it tries again after the window",
                        failures,
                        type(error).__name__,
                    )
                # A fixed deadline: each commit notifies, and a retry on every commit would PUT the batch again each time.
                deadline = time.monotonic() + self._window
                with self._cond:
                    while not self._closed and (left := deadline - time.monotonic()) > 0:
                        self._cond.wait(left)


def _lock_jobs(session: Session, run_ids: list[str]) -> dict[str, Any]:
    """Lock the ``jobs`` rows of the runs on the main database for the fence.

    Args:
        session: A session on the main database.
        run_ids: The run ids, sorted.

    Returns:
        The locked rows' id, generation, owner and recorded shard, by run id.
    """
    # One order of the ``jobs`` row locks keeps two flushes of the same runs from deadlocking.
    return {
        row.optimization_id: row
        for row in session.execute(
            select(JobModel.optimization_id, JobModel.execution_generation, JobModel.username, JobModel.step_log_shard)
            .where(JobModel.optimization_id.in_(run_ids))
            .order_by(JobModel.optimization_id)
            .with_for_update()
        )
    }


def _lock_chats(session: Session, run_ids: list[str]) -> dict[str, Any]:
    """Lock the chat workspaces among the ids, so their tree objects land under the chat's own owner (SKY-1403).

    A chat has no steps: no step has the generation ``None``, so each step of these rows fails the fence.

    Args:
        session: A session on the main database, the one shard that holds chat workspaces.
        run_ids: The ids that are not a job, sorted.

    Returns:
        A row like the ones of :func:`_lock_jobs` for each chat workspace, by id.
    """
    if not run_ids:
        return {}
    found = session.scalars(
        select(ChatWorkspaceModel.id)
        .where(ChatWorkspaceModel.id.in_(run_ids))
        .order_by(ChatWorkspaceModel.id)
        .with_for_update()
    )
    return {
        workspace_id: SimpleNamespace(
            optimization_id=workspace_id, execution_generation=None, username=chat_owner(workspace_id)
        )
        for workspace_id in found
    }


def _fence_shard(session: Session, jobs: dict[str, Any], shard: str) -> dict[str, Any]:
    """Keep the locked jobs whose run records this shard, and record ``main`` for an unrecorded run on main.

    A pod whose map is older than another pod's can route a run to the wrong
    shard; the locked record decides. The ``main`` record of a run with no
    record commits with its first steps on the main database, so a later map
    with more shards keeps the run on ``main``.

    Args:
        session: The session on the main database that holds the ``jobs`` row locks.
        jobs: The locked rows, by run id.
        shard: The shard that the pack writes to.

    Returns:
        The rows of the runs whose steps may land on the shard; the steps of the others fail the fence.
    """
    unrecorded = sorted(run_id for run_id, job in jobs.items() if job.step_log_shard is None)
    if shard == MAIN and unrecorded:
        session.execute(
            update(JobModel)
            .where(JobModel.optimization_id.in_(unrecorded), JobModel.step_log_shard.is_(None))
            .values(step_log_shard=MAIN)
            .execution_options(synchronize_session=False)
        )
    kept = {
        run_id: job
        for run_id, job in jobs.items()
        if job.step_log_shard == shard or (job.step_log_shard is None and shard == MAIN)
    }
    if len(kept) < len(jobs):
        logger.error(
            "step log fence refused the steps of runs that record another shard than %s: %s",
            shard,
            sorted(set(jobs) - set(kept)),
        )
    return kept
