"""Persistence seam for the run record: every relay call a candidate makes (SKY-364).

The relay calls :meth:`PostgresRunCallStore.record_call` once for each call
out of a box. The store removes the given secret values from the bodies,
cuts bodies over :data:`BODY_CAP_BYTES`, and writes one ``run_calls`` row.
``run_candidates`` holds each candidate's role and lifecycle state. The live
read routes page through a candidate's calls with a per-candidate ``seq``
cursor.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..billing.usage_tags import LANE_KEY
from .artifacts import make_storable
from .models import JobModel, RunCallModel, RunCandidateModel

BODY_CAP_BYTES = 64 * 1024
# A failure reason can carry a whole stage error or exception text; every polling page reads it.
FAILURE_REASON_CAP_BYTES = 4 * 1024
SECRET_MASK = "[REDACTED]"
CALL_KINDS = frozenset({"model", "mcp", "stage", "evaluator", "host", "egress"})
CANDIDATE_ID_MAX = 64
# A GEPA program event carries this flag: its calls are tagged with the
# proposal iteration, not with the program index in ``candidate_id`` (SKY-364).
PROGRAM_EVENT_KEY = "program_event"
# The state of a candidate that never got its own end mark, by the status its run ended with. ``paused`` is
# absent: a paused run continues, so its candidates still run.
END_STATES = {"success": "done", "stopped": "done", "failed": "failed", "cancelled": "failed"}


def close_run_candidates(session: Session, optimization_id: str, status: str, ended_at: datetime | None) -> None:
    """Give each candidate that still runs a final state, in the transaction that ends the run.

    An engine can leave a candidate without an end event: a budget cuts its
    scoring, its proposal changed nothing, or the worker died.

    Args:
        session: The session that wrote the run's status; the caller commits.
        optimization_id: The run.
        status: The status that the caller wrote; a status that does not end a run changes nothing.
        ended_at: The run's ``completed_at``. Each closed row keeps it, so
            :func:`reopen_run_candidates` can find these rows again.
    """
    state = END_STATES.get(status)
    if state is None:
        return
    session.execute(
        update(RunCandidateModel)
        .where(RunCandidateModel.optimization_id == optimization_id, RunCandidateModel.state == "running")
        .values(state=state, updated_at=ended_at or datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def reopen_run_candidates(session: Session, optimization_id: str, ended_at: datetime | None) -> None:
    """Set the candidates that the run's end closed back to ``running``, because the run resumes.

    A candidate with its own end mark keeps its state.

    Args:
        session: The session that resumes the run; the caller commits.
        optimization_id: The run.
        ended_at: The ``completed_at`` that the run had before the resume.
    """
    if ended_at is None:
        return
    session.execute(
        update(RunCandidateModel)
        .where(RunCandidateModel.optimization_id == optimization_id, RunCandidateModel.updated_at == ended_at)
        .values(state="running", updated_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def call_candidate_key(candidate: str, lane: str | None) -> str:
    """Return the run-record key of a candidate, scoped to its Auto lane.

    Auto lanes share one candidate id space, so the lane keeps two lanes'
    candidate ``"3"`` apart. ``":"`` keeps the key one URL path segment.

    Args:
        candidate: The candidate id that the call tag or the event carries.
        lane: The Auto lane tag, or None outside Auto.

    Returns:
        ``<lane>:<candidate>`` in a lane, else the candidate id.
    """
    return f"{lane}:{candidate}" if lane else candidate


def event_candidate_key(metrics: dict[str, Any]) -> str | None:
    """Return the run-record key that a scored-version event finishes.

    Args:
        metrics: A ``candidate`` or ``rejected`` event payload.

    Returns:
        The key its calls were recorded under, or None when the event names
        no recorded candidate, such as the GEPA seed, which no proposal made.
    """
    if metrics.get(PROGRAM_EVENT_KEY):
        iteration = metrics.get("iteration")
        candidate = None if iteration is None else str(iteration)
    else:
        candidate = metrics.get("candidate_id")
    if candidate in (None, ""):
        return None
    return call_candidate_key(str(candidate), metrics.get(LANE_KEY))


def _iso(value: datetime | None) -> str | None:
    """Return a stored timestamp as an aware ISO string; SQLite hands back naive UTC.

    Args:
        value: The stored timestamp, or ``None``.

    Returns:
        The aware ISO string, or ``None`` when no timestamp is stored.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _parse_timestamp(value: Any) -> datetime:
    """Return a call's start time as an aware datetime; now when absent or unreadable.

    Args:
        value: The start time as a datetime, an ISO string or another value.

    Returns:
        The aware start time.
    """
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return datetime.now(UTC)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)


def strip_secrets(text: str, secrets: list[str]) -> str:
    """Replace every occurrence of each secret value with a mask.

    Each secret is also matched in its JSON-escaped form, because bodies are
    mostly JSON and a server that echoes a header escapes quotes, backslashes
    and non-ASCII characters. Longer forms go first, so a secret that contains
    a shorter one is masked whole instead of leaving its remainder.

    Args:
        text: The body to clean.
        secrets: Secret values to remove; empty values are ignored.

    Returns:
        The body with no secret value left in it.
    """
    forms = {value for value in secrets if value}
    forms |= {json.dumps(value)[1:-1] for value in forms}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, SECRET_MASK)
    return text


def cut_body(text: str, cap: int = BODY_CAP_BYTES) -> tuple[str, int, bool]:
    """Cut a body to at most ``cap`` UTF-8 bytes.

    Args:
        text: The body, already free of secrets.
        cap: The byte cap.

    Returns:
        ``(stored_text, full_size_bytes, truncated)``.
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= cap:
        return text, len(encoded), False
    # errors="ignore" drops a multi-byte character the cap splits in two.
    return encoded[:cap].decode("utf-8", errors="ignore"), len(encoded), True


class PostgresRunCallStore:
    """Relay call records in ``run_calls`` and candidate states in ``run_candidates``."""

    def __init__(self, engine: Engine) -> None:
        """Bind the store to a SQLAlchemy engine.

        Args:
            engine: Engine whose schema carries ``run_calls`` and ``run_candidates``.
        """
        self._engine = engine

    def record_call(self, optimization_id: str, call: dict[str, Any], secrets: list[str]) -> int:
        """Write one relay call, with its secrets removed and its bodies cut.

        Secrets are removed before the cut, so a cut cannot split a secret and
        leave part of it in the stored body. The candidate is marked
        ``running`` only when it has no state yet; a finished state never changes.
        A box can report its last calls after the run ended, so a candidate that is
        new then gets the run's final state.

        Args:
            optimization_id: Owning job id.
            call: The call: ``candidate_id``, ``role``, ``kind``, ``target``,
                ``started_at`` (ISO string or datetime), ``duration_ms``,
                ``status``, ``failure_reason``, ``cost_usd``, ``request`` and
                ``response``.
            secrets: Every secret value the call could carry, including the
                resolved values of the user's ``${NAME}`` placeholders.

        Returns:
            The new call's ``seq``, which is also its cursor.

        Raises:
            ValueError: When ``kind`` is not a known call kind.
        """
        kind = str(call.get("kind") or "")
        if kind not in CALL_KINDS:
            raise ValueError(f"unknown run call kind: {kind!r}")
        # Before the mask: a NUL dropped after it could join the two parts of a secret.
        call = make_storable(call)
        request, request_bytes, request_truncated = cut_body(strip_secrets(str(call.get("request") or ""), secrets))
        response, response_bytes, response_truncated = cut_body(strip_secrets(str(call.get("response") or ""), secrets))
        failure_reason = call.get("failure_reason")
        candidate_id = str(call["candidate_id"])[:CANDIDATE_ID_MAX]
        role = str(call.get("role") or "")[:64]
        fields = {
            "optimization_id": optimization_id,
            "candidate_id": candidate_id,
            "role": role,
            "kind": kind,
            "target": strip_secrets(str(call.get("target") or ""), secrets)[:512],
            "started_at": _parse_timestamp(call.get("started_at")),
            "duration_ms": call.get("duration_ms"),
            "status": str(call.get("status") or "")[:16],
            "failure_reason": (
                None
                if failure_reason is None
                else cut_body(strip_secrets(str(failure_reason), secrets), FAILURE_REASON_CAP_BYTES)[0]
            ),
            "cost_usd": call.get("cost_usd"),
            "request": request,
            "request_bytes": request_bytes,
            "request_truncated": request_truncated,
            "response": response,
            "response_bytes": response_bytes,
            "response_truncated": response_truncated,
        }
        with Session(self._engine) as session:
            candidate = self._lock_candidate(session, optimization_id, candidate_id, role)
            # A call never changes a finished state: a partial re-evaluation of a scored version
            # (AutoResearch) logs no new progress event, so nothing would set it done again, and a
            # failed candidate stays failed, because a crashed case keeps it out of final selection.
            candidate.last_seq += 1
            seq = candidate.last_seq
            session.add(RunCallModel(seq=seq, **fields))
            session.commit()
            return seq

    def finish_candidate(self, optimization_id: str, candidate_id: str, state: str) -> bool:
        """Mark a candidate the run record already has ``done`` or ``failed``.

        This only updates: a candidate with no recorded calls gets no row.
        The caller keys the event with :func:`event_candidate_key`, the same
        key the calls used, so an update that matches no row means the
        candidate made no recorded call.

        Args:
            optimization_id: Owning job id.
            candidate_id: The candidate within the run.
            state: ``done`` or ``failed``.

        Returns:
            Whether a candidate row changed.

        Raises:
            ValueError: When ``state`` is not ``done`` or ``failed``.
        """
        if state not in {"done", "failed"}:
            raise ValueError(f"not a finished candidate state: {state!r}")
        with Session(self._engine) as session:
            result = session.execute(
                update(RunCandidateModel)
                .where(
                    RunCandidateModel.optimization_id == optimization_id,
                    RunCandidateModel.candidate_id == str(candidate_id)[:CANDIDATE_ID_MAX],
                )
                .values(state=state, updated_at=datetime.now(UTC))
            )
            session.commit()
            return bool(result.rowcount)

    def _lock_candidate(
        self, session: Session, optimization_id: str, candidate_id: str, role: str
    ) -> RunCandidateModel:
        """Share-lock the job, create the candidate row when it is missing, then lock it until the session commits.

        The lock serializes every write of one candidate, so ``last_seq`` grows
        in commit order: a reader that holds ``seq`` N can never later see a
        call with ``seq`` N or lower commit. Parallel candidates do not wait on
        each other. SQLite ignores ``FOR UPDATE``; it allows only one writer.

        The job lock comes first. The call insert needs a key share lock on the job, and a run
        or account delete locks the job and then deletes the candidate. With the candidate
        locked first, the two would wait for each other (SKY-733). SQLite has no row locks, so
        only PostgreSQL takes the job lock.

        Args:
            session: The open write session.
            optimization_id: Owning job id.
            candidate_id: The candidate within the run, already cut.
            role: The role to give a new candidate row.

        Returns:
            The locked candidate row, read fresh from the database.
        """
        postgres = self._engine.dialect.name == "postgresql"
        job = select(JobModel.status, JobModel.completed_at).where(JobModel.optimization_id == optimization_id)
        if postgres:
            job = job.with_for_update(read=True, key_share=True)
        status, ended_at = session.execute(job).one_or_none() or ("", None)
        state = END_STATES.get(status or "", "running")
        insert = postgres_insert if postgres else sqlite_insert
        session.execute(
            insert(RunCandidateModel)
            .values(
                optimization_id=optimization_id,
                candidate_id=candidate_id,
                role=role,
                state=state,
                # A row that starts closed keeps the run's end time, so a resume reopens it.
                updated_at=(ended_at if state != "running" else None) or datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=["optimization_id", "candidate_id"])
        )
        return session.scalars(
            select(RunCandidateModel)
            .where(
                RunCandidateModel.optimization_id == optimization_id,
                RunCandidateModel.candidate_id == candidate_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()

    def list_calls(self, optimization_id: str, candidate_id: str, *, since: int = 0, limit: int = 100) -> list[dict]:
        """Return a candidate's calls after the ``since`` cursor, oldest first.

        Args:
            optimization_id: Owning job id.
            candidate_id: The candidate within the run.
            since: The last call ``seq`` the caller holds; ``0`` for the start.
            limit: The most calls to return.

        Returns:
            The call records, in ``seq`` order.
        """
        with Session(self._engine) as session:
            rows = session.scalars(
                select(RunCallModel)
                .where(
                    RunCallModel.optimization_id == optimization_id,
                    RunCallModel.candidate_id == str(candidate_id)[:CANDIDATE_ID_MAX],
                    RunCallModel.seq > since,
                )
                .order_by(RunCallModel.seq)
                .limit(limit)
            ).all()
            return [self._call_record(row) for row in rows]

    def get_candidate(self, optimization_id: str, candidate_id: str) -> dict | None:
        """Return one candidate's summary, or ``None`` when it has no row.

        Args:
            optimization_id: Owning job id.
            candidate_id: The candidate within the run.

        Returns:
            The candidate summary, or ``None``.
        """
        with Session(self._engine) as session:
            candidate = session.get(RunCandidateModel, (optimization_id, str(candidate_id)[:CANDIDATE_ID_MAX]))
            if candidate is None:
                return None
            return self._summaries(session, optimization_id, [candidate])[0]

    def list_candidates(self, optimization_id: str, *, limit: int = 100, offset: int = 0) -> list[dict]:
        """Return one page of the run's candidates with role, state, call count and cost so far.

        Args:
            optimization_id: Owning job id.
            limit: The most candidates to return.
            offset: The number of candidates to skip, in start order.

        Returns:
            One summary for each candidate on the page, in start order.
        """
        with Session(self._engine) as session:
            candidates = session.scalars(
                select(RunCandidateModel)
                .where(RunCandidateModel.optimization_id == optimization_id)
                .order_by(RunCandidateModel.started_at, RunCandidateModel.candidate_id)
                .offset(offset)
                .limit(limit)
            ).all()
            return self._summaries(session, optimization_id, list(candidates))

    @staticmethod
    def _summaries(session: Session, optimization_id: str, candidates: list[RunCandidateModel]) -> list[dict]:
        """Project candidate rows onto summaries, totalling only their own calls.

        Args:
            session: The open read session.
            optimization_id: Owning job id.
            candidates: The candidate rows to summarize.

        Returns:
            One summary for each row, in the given order.
        """
        if not candidates:
            return []
        totals = {
            candidate_id: (int(count), float(cost or 0.0))
            for candidate_id, count, cost in session.execute(
                select(RunCallModel.candidate_id, func.count(RunCallModel.id), func.sum(RunCallModel.cost_usd))
                .where(
                    RunCallModel.optimization_id == optimization_id,
                    RunCallModel.candidate_id.in_([candidate.candidate_id for candidate in candidates]),
                )
                .group_by(RunCallModel.candidate_id)
            ).all()
        }
        return [
            {
                "candidate_id": candidate.candidate_id,
                "role": candidate.role,
                "state": candidate.state,
                "call_count": totals.get(candidate.candidate_id, (0, 0.0))[0],
                "cost_usd": totals.get(candidate.candidate_id, (0, 0.0))[1],
                "started_at": _iso(candidate.started_at),
                "updated_at": _iso(candidate.updated_at),
            }
            for candidate in candidates
        ]

    @staticmethod
    def _call_record(row: RunCallModel) -> dict[str, Any]:
        """Project an ORM row onto the record shape the read routes serve.

        Args:
            row: The run call row.

        Returns:
            The call record.
        """
        return {
            "id": int(row.id),
            "seq": int(row.seq),
            "candidate_id": row.candidate_id,
            "role": row.role,
            "kind": row.kind,
            "target": row.target,
            "started_at": _iso(row.started_at),
            "duration_ms": row.duration_ms,
            "status": row.status,
            "failure_reason": row.failure_reason,
            "cost_usd": row.cost_usd,
            "request": row.request,
            "request_bytes": row.request_bytes,
            "request_truncated": row.request_truncated,
            "response": row.response,
            "response_bytes": row.response_bytes,
            "response_truncated": row.response_truncated,
        }
