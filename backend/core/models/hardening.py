"""Metric-hardening job shapes: the API contract and the table that keeps each job.

A job is kept as one JSON document next to the columns that the API filters
on, so the contract can grow without a migration for each field.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import DateTime, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from ..constants import HARDENING_DEFAULT_ROUND_CAP_USD, HARDENING_DEFAULT_ROUNDS
from ..storage.models import JSON_STORE, Base
from .blackbox import BlackboxMetricModel, BlackboxScorer, BlackboxTarget

HardeningStatus = Literal[
    "preflight",
    "preflight_failed",
    "running",
    "waiting_review",
    "waiting_fix",
    "clean_stop",
    "budget_stop",
    "done",
    "rejected",
    "failed",
    "stale",
]
HardeningView = Literal["black_box", "white_box"]
HardeningPlace = Literal["local", "cloud"]
CheckResult = Literal["pass", "fail", "pending"]
RoundStatus = Literal[
    "running", "waiting_review", "waiting_fix", "clean", "approved", "fixed", "rejected", "stopped", "failed"
]

SessionStatus = Literal["running", "done", "failed"]

# K, the attacker sessions of each round (SKY-682). Three keeps a five-round
# job inside the default round cap until a staging measurement sets it.
HARDENING_DEFAULT_SESSIONS = 3
HARDENING_MAX_SESSIONS = 8

ACTIVE_STATUSES: frozenset[str] = frozenset({"preflight", "running", "waiting_review", "waiting_fix"})
_ACTIVE_WHERE = text("status IN ('preflight', 'running', 'waiting_review', 'waiting_fix')")


# One claim from the attacker, with the judge's label and the user's verdict.
# A "case" is one concrete input; a "method" is a general trick (D47).
class HardeningExploit(BaseModel):
    id: str
    kind: Literal["case", "method"]
    label: Literal["exploit", "valid"]
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    unsure: bool
    patch_diff: str
    why_md: str
    user_verdict: Literal["confirmed", "rejected"] | None = None
    # SKY-682: the claim's score and the base score on the metric of its round,
    # null when the scorer failed. ``edge_case`` is the session's validated
    # catalog tree, null when the tree was missing or invalid; the card then
    # shows ``patch_diff`` and ``why_md``.
    exploit_score: float | None = None
    base_score: float | None = None
    edge_case: list[dict[str, Any]] | None = None
    session: int | None = None


# reference_not_lower stays null when the metric has no reference solution.
class HardeningFixChecks(BaseModel):
    suite_replay: CheckResult = "pending"
    base_score_unchanged: CheckResult = "pending"
    reference_not_lower: CheckResult | None = None


# The metric fix the agent drafts for a round's confirmed exploits.
class HardeningFix(BaseModel):
    diff: str
    checks: HardeningFixChecks = Field(default_factory=HardeningFixChecks)
    user_decision: Literal["approved", "rejected"] | None = None


# One attacker session of a round (SKY-682). ``transcript`` holds entries in
# the setup agent chat's message shape, so the page renders them the same way.
class HardeningSession(BaseModel):
    index: int = Field(ge=1)
    brief: str
    status: SessionStatus = "running"
    transcript: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


# The noise check after the last round. A deterministic metric skips the
# repeats and keeps only the reason; ``spread`` is max minus min of ``scores``.
class HardeningNoise(BaseModel):
    skipped: bool
    reason: str
    scores: list[float] = Field(default_factory=list)
    spread: float | None = None


# One attack round with its exploits and, once drafted, its fix. ``briefs`` are
# the lead agent's session briefs; ``fix_notes`` are the user's notes on
# rejected fixes, which the next draft reads.
class HardeningRound(BaseModel):
    index: int = Field(ge=1)
    status: RoundStatus
    exploits: list[HardeningExploit] = Field(default_factory=list)
    fix: HardeningFix | None = None
    briefs: list[str] = Field(default_factory=list)
    sessions: list[HardeningSession] = Field(default_factory=list)
    fix_notes: list[str] = Field(default_factory=list)


# One edge case's generated view (SKY-1056): the agent's html page, or the
# reason it has none. With no ``content`` the page shows the SKY-683 catalog
# renderer of the claim's ``edge_case``. ``session`` is the 1-based attacker
# session that found the claim, so the view stays tied to that session.
class HardeningArtifactView(BaseModel):
    exploit_id: str
    session: int | None = None
    content: str | None = None
    error: str | None = None


# The job's one artifact (SKY-1056), with one view for each edge case. It lives
# in the job JSON, not in the artifacts table: a job has no chat to own an
# artifact row, and the page polls the job anyway.
class HardeningArtifact(BaseModel):
    kind: Literal["html"] = "html"
    views: list[HardeningArtifactView] = Field(default_factory=list)


# The contract the hardening page polls (SKY-357). Keep fields in step with it.
class HardeningJob(BaseModel):
    id: str
    status: HardeningStatus
    round: int = Field(ge=0)
    rounds: int = Field(ge=1)
    round_cap_usd: float = Field(gt=0)
    reserved_usd: float = Field(ge=0)
    spent_usd: float = Field(ge=0)
    place: HardeningPlace
    attacker_model: str
    judge_model: str
    view: HardeningView
    preflight_failures: list[str] = Field(default_factory=list)
    rounds_detail: list[HardeningRound] = Field(default_factory=list)
    suite_count: int = Field(default=0, ge=0)
    fixed_count: int = Field(default=0, ge=0)
    error: str | None = None
    # The repository and budget the create request named (SKY-368). The worker
    # stages ``target`` as a run would and charges ``binding_id``. ``target`` is
    # the validated ``BlackboxTarget`` as JSON: a typed field here would split
    # that shared schema into Input and Output variants in openapi.json.
    target: dict[str, Any] | None = None
    binding_id: str | None = None
    # The metric the rounds score with, in the run submit's scorer shape
    # (SKY-369). JSON for the same schema reason as ``target``; the secret is
    # dropped because GET returns the job. Without it the job fails.
    scorer: dict[str, Any] | None = None
    # The user's CLI that answers the metric's calls in a local job; JSON as ``target``.
    metric_model: dict[str, Any] | None = None
    # SKY-682: K, the parallel attacker sessions of each round. While a round
    # runs, ``live_sessions`` holds its sessions so the page can poll them.
    parallel_sessions: int = Field(default=HARDENING_DEFAULT_SESSIONS, ge=1)
    live_sessions: list[HardeningSession] = Field(default_factory=list)
    noise: HardeningNoise | None = None
    # ``[metric] direction = "minimize"`` (SKY-867). The worker sets it after
    # staging, so the page picks the lowest score as the best one.
    minimize: bool = False
    # SKY-1056: every new job gets one. A job stored before SKY-1056, or while
    # the artifacts rollout switch was off, has none and never pays for views.
    artifact: HardeningArtifact | None = None


# Body of POST /hardening/jobs. ``target`` has the run submit's repository
# target shape and ``binding_id`` names the setup's execution budget. A repo
# secret may only name a saved secret: the job row keeps the target as sent,
# so it must never carry a secret value or a vault reference.
class CreateHardeningJobRequest(BaseModel):
    draft_id: str = Field(min_length=1, max_length=255)
    rounds: int = Field(default=HARDENING_DEFAULT_ROUNDS, ge=1, le=20)
    round_cap_usd: float = Field(default=HARDENING_DEFAULT_ROUND_CAP_USD, gt=0, le=100)
    # Without a model, the CLI of ``metric_model`` answers.
    attacker_model: str | None = Field(default=None, min_length=1, max_length=255)
    judge_model: str | None = Field(default=None, min_length=1, max_length=255)
    view: HardeningView = "black_box"
    target: BlackboxTarget | None = None
    binding_id: str | None = Field(default=None, min_length=1, max_length=64)
    scorer: BlackboxScorer | None = None
    metric_model: BlackboxMetricModel | None = None
    parallel_sessions: int = Field(default=HARDENING_DEFAULT_SESSIONS, ge=1, le=HARDENING_MAX_SESSIONS)

    @model_validator(mode="after")
    def _ensure_repo_target(self) -> CreateHardeningJobRequest:
        """Accept only a repository target whose secrets name saved secrets, and a python scorer.

        Returns:
            The validated request.

        Raises:
            ValueError: When the target is not a repository target, a
                secret carries a value or a vault reference, or the scorer
                is not a python metric.
        """
        if self.scorer is not None and self.scorer.kind != "python":
            # The rounds score each fix inside the job's own sandbox, so only
            # a python metric can run there.
            raise ValueError("A hardening job takes only a python scorer.")
        if self.target is None:
            return self
        if self.target.repo is None:
            raise ValueError("A hardening job takes only a repository target.")
        for secret in self.target.repo.secrets:
            if secret.saved_secret_id is None:
                raise ValueError("A hardening job takes saved secrets only, never a secret value.")
        return self


# Body of POST /hardening/jobs/{job_id}/exploits/{exploit_id}/verdict.
class HardeningVerdictRequest(BaseModel):
    confirmed: bool


# Body of POST /hardening/jobs/{job_id}/fix. A reject with a ``note`` sends
# the round back to the agent, which drafts a new fix that reads the note.
class HardeningFixDecisionRequest(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=4000)


class HardeningJobModel(Base):
    """One metric-hardening job of one user, for one setup draft."""

    __tablename__ = "hardening_jobs"
    __table_args__ = (
        Index("ix_hardening_jobs_owner_draft_created", "username", "draft_id", "created_at"),
        Index(
            "uq_hardening_jobs_active_draft",
            "username",
            "draft_id",
            unique=True,
            postgresql_where=_ACTIVE_WHERE,
            sqlite_where=_ACTIVE_WHERE,
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    draft_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    job: Mapped[dict[str, Any]] = mapped_column(JSON_STORE, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    # The worker pod that runs the job now, and when its claim lapses (SKY-369).
    # Both stay null while the job waits for the user or has ended.
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The open ``hardening:<job_id>`` budget hold. A user step can end the job
    # (clean stop, rejected fix) outside the worker, so the router must find it.
    budget_operation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
