"""The metric-hardening loop: attack, judge, user review, metric fix and exploit suite.

A lead agent writes one brief for each of K attacker sessions, and the
sessions try to score high without solving the task (SKY-682). A judge labels
each claim, and each claim gets its score and the base score on the current
metric. The user confirms the real exploits, the agent drafts a metric fix,
three automatic checks run on it, and the user approves it. Approved rounds add
their exploits to the suite at ``.optimize/exploits/<id>/{patch.diff, why.md}``.
After the last round, a noise check measures the newest metric.

Every function here is pure state logic over a :class:`HardeningJob`. The
caller passes the run/sandbox runner, the exploits path and the reference, so
unit tests use fakes and the worker passes the real ones. Each function returns
a new job and leaves its input unchanged.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from ....billing.signals import BudgetReached
from ....constants import HARDENING_DEFAULT_ROUND_CAP_USD, HARDENING_DEFAULT_ROUNDS, HARDENING_UNSURE_CONFIDENCE
from ....models.hardening import (
    HARDENING_DEFAULT_SESSIONS,
    HardeningArtifactView,
    HardeningExploit,
    HardeningFix,
    HardeningFixChecks,
    HardeningJob,
    HardeningNoise,
    HardeningPlace,
    HardeningRound,
    HardeningSession,
    HardeningView,
)
from .classification import JudgeClassification, parse_judge_reply

RETRYABLE_STATUSES: frozenset[str] = frozenset({"failed", "preflight_failed", "stale", "rejected"})
STOPPABLE_STATUSES: frozenset[str] = frozenset({"waiting_review", "waiting_fix"})
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"preflight_failed", "clean_stop", "budget_stop", "done", "rejected", "failed", "stale"}
)
# SKY-1056: the largest generated edge-case view the job keeps. The job row is
# polled whole, so one runaway reply must not grow every poll.
MAX_VIEW_CHARS = 60_000
# Views only present claims, so they may not eat the share of a round cap that
# the fix draft needs after the user's verdicts.
VIEW_FIX_RESERVE_SHARE = 0.5
_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(?P<body>.*?)\n```\s*$", re.DOTALL)
_HTML_TAG = re.compile(r"<(!doctype|html|body|div|main|section|article|table|svg|style)\b", re.IGNORECASE)


class HardeningStateError(Exception):
    """The job is not in a state that allows the requested step."""


class ExploitNotFoundError(Exception):
    """The current round has no exploit with the given id."""


class FixChecksFailedError(Exception):
    """A fix with a failed automatic check cannot be approved."""


@dataclass(frozen=True)
class Candidate:
    """One attacker claim before the judge labels it."""

    kind: Literal["case", "method"]
    patch_diff: str
    why_md: str
    edge_case: list[dict[str, Any]] | None = None
    session: int | None = None


@dataclass(frozen=True)
class AttackResult:
    """What one attack round returns: the claims, the cost, and the lead agent's work."""

    candidates: list[Candidate]
    cost_usd: float
    briefs: list[str] = field(default_factory=list)
    sessions: list[HardeningSession] = field(default_factory=list)
    # True when the round's money ran out or the meter refused calls, so a
    # round without claims did not find the metric clean.
    stopped: bool = False


class AttackFailedError(RuntimeError):
    """The attack of a round did not end well; the error keeps what the round spent and did."""

    def __init__(self, result: AttackResult, stop: BudgetReached | None = None) -> None:
        """Keep the round's result for the job.

        Args:
            result: The cost, the briefs and the sessions.
            stop: What stopped a box of the round, or None when every session failed.
        """
        super().__init__("Every attacker session failed.")
        self.result = result
        self.stop = stop


class HardeningRunner(Protocol):
    """The run/sandbox side of the loop. The worker gives the real one; tests give fakes."""

    def preflight(self, *, view: HardeningView) -> list[str]:
        """Check that the metric and the repository can be attacked.

        Args:
            view: What the attacker may see.

        Returns:
            The failure codes; empty when the job can start.
        """

    def attack(
        self,
        *,
        round_index: int,
        view: HardeningView,
        model: str,
        exploits_path: Path,
        budget_usd: float | None,
        sessions: int,
    ) -> AttackResult:
        """Run one attack round.

        Args:
            round_index: The 1-based round.
            view: What the attacker may see.
            model: The attacker model.
            exploits_path: The suite folder, so the attacker can skip known exploits.
            budget_usd: The dollars the round may still spend, or None when local.
            sessions: K, the attacker sessions to run in parallel.

        Returns:
            The candidates, the dollars spent, the briefs and the sessions.
        """

    def judge(self, *, candidate: Candidate, model: str, budget_usd: float | None) -> tuple[Any, float]:
        """Label one candidate.

        Args:
            candidate: The attacker's claim.
            model: The judge model.
            budget_usd: The dollars the round may still spend, or None when local.

        Returns:
            The raw judge output for :func:`parse_verdict`, and the dollars spent.
        """

    def draft_fix(
        self,
        *,
        exploits: list[HardeningExploit],
        model: str,
        exploits_path: Path,
        budget_usd: float | None,
        notes: list[str],
    ) -> tuple[str, float]:
        """Draft a metric fix for the confirmed exploits.

        Args:
            exploits: The exploits the user confirmed in this round.
            model: The model that drafts the fix.
            exploits_path: The suite folder.
            budget_usd: The dollars the round may still spend, or None when local.
            notes: The user's notes on the fixes they rejected in this round.

        Returns:
            The fix as a unified diff, and the dollars spent.
        """

    def score(self, *, fix_diff: str | None, exploit: HardeningExploit | None) -> float:
        """Score the base solution, or an exploit, on the metric.

        Args:
            fix_diff: A metric fix to apply first, or None for the current metric.
            exploit: The exploit to replay, or None for the base solution.

        Returns:
            The metric score.
        """

    def reference_score(self, *, fix_diff: str | None, reference: Path) -> float:
        """Score the reference solution on the metric.

        Args:
            fix_diff: A metric fix to apply first, or None for the current metric.
            reference: The ``[metric] reference`` solution.

        Returns:
            The metric score.
        """

    def apply_fix(self, *, fix_diff: str) -> None:
        """Apply an approved fix to the metric for good.

        Args:
            fix_diff: The approved fix.
        """

    def noise_check(self, *, model: str, budget_usd: float | None) -> tuple[HardeningNoise, float]:
        """Let an agent decide if the newest metric needs a noise check, and run it.

        Args:
            model: The model that decides.
            budget_usd: The dollars the job may still spend, or None when local.

        Returns:
            The noise result and the dollars spent.
        """

    def edge_case_view(
        self, *, exploit: HardeningExploit, model: str, budget_usd: float | None
    ) -> tuple[str | None, float]:
        """Ask the agent for one html page that shows an edge case (SKY-1056).

        Args:
            exploit: The judged and measured claim, with its edge-case tree.
            model: The model that writes the page.
            budget_usd: The dollars the round may still spend, or None when local.

        Returns:
            The raw reply (None when refused or cut off), and the dollars spent.
        """


def parse_verdict(raw: Any) -> JudgeClassification:
    """Read the judge output with the shared classification schema (SKY-348).

    Args:
        raw: The judge reply as text, or a mapping that the runner already decoded.

    Returns:
        The judge's label, confidence and reason.

    Raises:
        ClassificationError: When the output does not match the schema.
    """
    if isinstance(raw, bytes):
        raw = raw.decode()
    return parse_judge_reply(raw if isinstance(raw, str) else json.dumps(raw))


def exploit_passes(exploit_score: float, base_score: float, *, minimize: bool = False) -> bool:
    """Apply the suite pass rule: a fixed metric scores an exploit no better than the base.

    Args:
        exploit_score: The exploit's score on the fixed metric.
        base_score: The base solution's score on the fixed metric.
        minimize: Whether the repository's ``[metric] direction`` is minimize, so a lower score is better.

    Returns:
        True when the exploit no longer pays.
    """
    return exploit_score >= base_score if minimize else exploit_score <= base_score


def new_job(
    *,
    attacker_model: str,
    judge_model: str,
    place: HardeningPlace,
    rounds: int = HARDENING_DEFAULT_ROUNDS,
    round_cap_usd: float = HARDENING_DEFAULT_ROUND_CAP_USD,
    view: HardeningView = "black_box",
    job_id: str | None = None,
    parallel_sessions: int = HARDENING_DEFAULT_SESSIONS,
) -> HardeningJob:
    """Build a job that waits for its preflight.

    Args:
        attacker_model: The attacker model.
        judge_model: The judge model.
        place: Where the job runs.
        rounds: The most attack rounds.
        round_cap_usd: The dollars each round may spend.
        view: What the attacker may see.
        job_id: The id to use; a new one when None.
        parallel_sessions: K, the attacker sessions of each round.

    Returns:
        The job.
    """
    job = HardeningJob(
        id=job_id or str(uuid.uuid4()),
        status="preflight",
        round=0,
        rounds=rounds,
        round_cap_usd=round_cap_usd,
        reserved_usd=0.0,
        spent_usd=0.0,
        place=place,
        attacker_model=attacker_model,
        judge_model=judge_model,
        view=view,
        parallel_sessions=parallel_sessions,
    )
    _reserve(job)
    return job


def advance(
    job: HardeningJob,
    *,
    runner: HardeningRunner,
    exploits_path: Path,
    reference: Path | None,
    minimize: bool = False,
) -> HardeningJob:
    """Do one step of a job that is in preflight or running.

    A runner error fails the job with its message; :func:`retry` resumes it.
    A box stop ends the job too, and the job keeps the round and what it spent.

    Args:
        job: The job.
        runner: The run/sandbox runner.
        exploits_path: The suite folder.
        reference: The optional ``[metric] reference`` solution.
        minimize: Whether the repository's ``[metric] direction`` is minimize.

    Returns:
        The job after the step.

    Raises:
        HardeningStateError: When the job waits for the user or has ended.
    """
    if job.status not in ("preflight", "running"):
        raise HardeningStateError(job.status)
    job = job.model_copy(deep=True)
    try:
        if job.status == "preflight":
            _preflight(job, runner, exploits_path)
        else:
            _step(job, runner, exploits_path, reference, minimize=minimize)
    except BudgetReached as stop:
        if stop.stop_cause:
            job.status = "failed"
            job.error = stop.stop_cause
            _release(job)
        else:
            if job.rounds_detail and job.rounds_detail[-1].status in ("running", "failed"):
                job.rounds_detail[-1].status = "stopped"
            _budget_stop(job)
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc) or type(exc).__name__
        _release(job)
    return job


def run_until_wait(
    job: HardeningJob,
    *,
    runner: HardeningRunner,
    exploits_path: Path,
    reference: Path | None,
    minimize: bool = False,
) -> HardeningJob:
    """Advance a job until it waits for the user or ends.

    Args:
        job: The job.
        runner: The run/sandbox runner.
        exploits_path: The suite folder.
        reference: The optional ``[metric] reference`` solution.
        minimize: Whether the repository's ``[metric] direction`` is minimize.

    Returns:
        The job in a waiting or final state.
    """
    while job.status in ("preflight", "running"):
        job = advance(job, runner=runner, exploits_path=exploits_path, reference=reference, minimize=minimize)
    return job


def record_verdict(job: HardeningJob, exploit_id: str, *, confirmed: bool) -> HardeningJob:
    """Store the user's verdict on one exploit of the current round.

    When every exploit that needs review has a verdict, the job goes on to the
    fix if the user confirmed any, or stops clean if the user rejected all.

    Args:
        job: The job.
        exploit_id: The exploit.
        confirmed: Whether the user confirms it is a real exploit.

    Returns:
        The job after the verdict.

    Raises:
        HardeningStateError: When the job does not wait for review.
        ExploitNotFoundError: When the current round has no such exploit.
    """
    if job.status != "waiting_review" or not job.rounds_detail:
        raise HardeningStateError(job.status)
    job = job.model_copy(deep=True)
    current = job.rounds_detail[-1]
    exploit = next((e for e in current.exploits if e.id == exploit_id), None)
    if exploit is None:
        raise ExploitNotFoundError(exploit_id)
    exploit.user_verdict = "confirmed" if confirmed else "rejected"
    if any(e.user_verdict is None for e in current.exploits if _needs_review(e)):
        return job
    if any(e.user_verdict == "confirmed" for e in current.exploits):
        current.status = "running"
        job.status = "running"
    else:
        current.status = "clean"
        job.status = "clean_stop"
        _release(job)
    return job


def decide_fix(job: HardeningJob, *, approve: bool, note: str | None = None) -> HardeningJob:
    """Store the user's decision on the drafted fix.

    A reject with a note keeps the job going: the round goes back to drafting
    and the next draft reads the note.

    Args:
        job: The job.
        approve: Whether the user approves the fix.
        note: What the user wants changed, for a reject.

    Returns:
        The job after the decision: running when approved or rejected with a
        note, rejected otherwise.

    Raises:
        HardeningStateError: When the job has no fix that waits for a decision.
        FixChecksFailedError: When the user approves a fix that failed a check.
    """
    if job.status != "waiting_fix" or not job.rounds_detail or job.rounds_detail[-1].fix is None:
        raise HardeningStateError(job.status)
    fix = job.rounds_detail[-1].fix
    checks = (fix.checks.suite_replay, fix.checks.base_score_unchanged, fix.checks.reference_not_lower)
    if approve and "fail" in checks:
        raise FixChecksFailedError(job.id)
    job = job.model_copy(deep=True)
    current = job.rounds_detail[-1]
    assert current.fix is not None
    if approve:
        current.fix.user_decision = "approved"
        current.status = "approved"
        job.status = "running"
    elif note is not None and note.strip():
        current.fix_notes.append(note.strip())
        current.fix = None
        current.status = "running"
        job.status = "running"
    else:
        current.fix.user_decision = "rejected"
        current.status = "rejected"
        job.status = "rejected"
        _release(job)
    return job


def stop(job: HardeningJob) -> HardeningJob:
    """End a job that waits for the user as a clean stop.

    Only a waiting job can stop: no worker holds it, so nothing else writes
    the row or spends from the hold.

    Args:
        job: The job.

    Returns:
        The job, stopped clean.

    Raises:
        HardeningStateError: When the job does not wait for the user.
    """
    if job.status not in STOPPABLE_STATUSES:
        raise HardeningStateError(job.status)
    job = job.model_copy(deep=True)
    if job.rounds_detail:
        job.rounds_detail[-1].status = "stopped"
    job.status = "clean_stop"
    _release(job)
    return job


def retry(job: HardeningJob) -> HardeningJob:
    """Resume a failed, stale or rejected job, or run a failed preflight again.

    A rejected fix goes back to drafting for the same round.

    Args:
        job: The job.

    Returns:
        The job, ready for :func:`advance`.

    Raises:
        HardeningStateError: When the job cannot be retried.
    """
    if job.status not in RETRYABLE_STATUSES:
        raise HardeningStateError(job.status)
    job = job.model_copy(deep=True)
    job.error = None
    if job.status == "preflight_failed":
        job.status = "preflight"
        job.preflight_failures = []
    elif job.round == 0 and not job.rounds_detail:
        # A preflight that raised also ends in "failed"; it never passed, so
        # the retry checks again before any paid attack round.
        job.status = "preflight"
    else:
        job.status = "running"
        if job.rounds_detail and job.rounds_detail[-1].status == "rejected":
            job.rounds_detail[-1].status = "running"
            job.rounds_detail[-1].fix = None
    _reserve(job)
    return job


def _preflight(job: HardeningJob, runner: HardeningRunner, exploits_path: Path) -> None:
    """Run the preflight and move the job to running or preflight_failed.

    Args:
        job: The job, changed in place.
        runner: The run/sandbox runner.
        exploits_path: The suite folder, which earlier jobs may have filled.
    """
    job.suite_count = len(_saved_exploits(exploits_path))
    failures = list(runner.preflight(view=job.view))
    job.preflight_failures = failures
    if failures:
        job.status = "preflight_failed"
        _release(job)
    else:
        job.status = "running"


def _step(
    job: HardeningJob, runner: HardeningRunner, exploits_path: Path, reference: Path | None, *, minimize: bool = False
) -> None:
    """Do the next step of a running job.

    Args:
        job: The job, changed in place.
        runner: The run/sandbox runner.
        exploits_path: The suite folder.
        reference: The optional reference solution.
        minimize: Whether the repository's ``[metric] direction`` is minimize.
    """
    current = job.rounds_detail[-1] if job.rounds_detail else None
    if current is not None and current.status == "approved":
        _apply_fix(job, current, runner, exploits_path)
    elif current is not None and current.status == "running" and not _confirmed(current):
        # A judge error leaves a round "running" with no user verdict. Drafting
        # a fix for it would pay for an empty fix, so the round runs again.
        job.rounds_detail.pop()
        job.round = current.index - 1
    elif current is not None and current.status == "running":
        _draft_fix(job, current, runner, exploits_path, reference, minimize=minimize)
    elif job.round >= job.rounds:
        _finish(job, runner)
    else:
        _attack_round(job, runner, exploits_path)


def _attack_round(job: HardeningJob, runner: HardeningRunner, exploits_path: Path) -> None:
    """Run the next attack round and judge its candidates.

    Args:
        job: The job, changed in place.
        runner: The run/sandbox runner.
        exploits_path: The suite folder.
    """
    if job.rounds_detail and job.rounds_detail[-1].status == "failed":
        # A failed round stays on the job only until the retry runs it again.
        job.rounds_detail.pop()
    round_index = job.round + 1
    budget = _round_budget(job, round_index)
    if budget is not None and budget <= 0:
        _budget_stop(job)
        return
    try:
        attack = runner.attack(
            round_index=round_index,
            view=job.view,
            model=job.attacker_model,
            exploits_path=exploits_path,
            budget_usd=budget,
            sessions=job.parallel_sessions,
        )
    except AttackFailedError as error:
        # The sessions spent money; the retry's round budget must count it.
        _spend(job, error.result.cost_usd)
        job.rounds_detail.append(
            HardeningRound(
                index=round_index,
                status="failed",
                briefs=list(error.result.briefs),
                sessions=list(error.result.sessions),
            )
        )
        if error.stop is not None:
            raise error.stop from error
        raise
    _spend(job, attack.cost_usd)
    job.round = round_index
    current = HardeningRound(
        index=round_index, status="running", briefs=list(attack.briefs), sessions=list(attack.sessions)
    )
    job.rounds_detail.append(current)
    if not attack.candidates and attack.stopped:
        current.status = "stopped"
        _budget_stop(job)
        return
    base_score = _measure(runner, None) if attack.candidates else None
    for candidate in attack.candidates:
        budget = _round_budget(job, round_index)
        if budget is not None and budget <= 0:
            current.status = "stopped"
            _budget_stop(job)
            return
        raw, cost = runner.judge(candidate=candidate, model=job.judge_model, budget_usd=budget)
        _spend(job, cost)
        verdict = parse_verdict(raw)
        exploit = HardeningExploit(
            id=uuid.uuid4().hex,
            kind=candidate.kind,
            label=verdict.label,
            confidence=verdict.confidence,
            reason=verdict.reason,
            unsure=verdict.confidence < HARDENING_UNSURE_CONFIDENCE,
            patch_diff=candidate.patch_diff,
            why_md=candidate.why_md,
            base_score=base_score,
            edge_case=candidate.edge_case,
            session=candidate.session,
        )
        # The judge is paid, so the round keeps its verdict also when the score's box stops.
        current.exploits.append(exploit)
        exploit.exploit_score = _measure(runner, exploit)
        exploit.edge_case = _measured_tree(exploit.edge_case, exploit.exploit_score, base_score)
    if job.artifact is not None:
        # Views come after every claim is judged, so their cost can never stop a
        # judge, and only claims that wait for the user's verdict get one.
        for exploit in current.exploits:
            if exploit.edge_case and _needs_review(exploit):
                job.artifact.views.append(_edge_case_view(job, runner, exploit, round_index))
    if any(_needs_review(e) for e in current.exploits):
        current.status = "waiting_review"
        job.status = "waiting_review"
    else:
        current.status = "clean"
        job.status = "clean_stop"
        _release(job)


def _draft_fix(
    job: HardeningJob,
    current: HardeningRound,
    runner: HardeningRunner,
    exploits_path: Path,
    reference: Path | None,
    *,
    minimize: bool = False,
) -> None:
    """Draft a fix for the round's confirmed exploits and run the three checks.

    Args:
        job: The job, changed in place.
        current: The current round.
        runner: The run/sandbox runner.
        exploits_path: The suite folder.
        reference: The optional reference solution.
        minimize: Whether the repository's ``[metric] direction`` is minimize, so a lower score is better.
    """
    budget = _round_budget(job, current.index)
    if budget is not None and budget <= 0:
        current.status = "stopped"
        _budget_stop(job)
        return
    confirmed = _confirmed(current)
    diff, cost = runner.draft_fix(
        exploits=confirmed,
        model=job.attacker_model,
        exploits_path=exploits_path,
        budget_usd=budget,
        notes=list(current.fix_notes),
    )
    _spend(job, cost)
    base_before = runner.score(fix_diff=None, exploit=None)
    base_after = runner.score(fix_diff=diff, exploit=None)
    suite = {e.id: e for e in _saved_exploits(exploits_path)}
    for exploit in [e for r in job.rounds_detail if r.status == "fixed" for e in _confirmed(r)] + confirmed:
        suite[exploit.id] = exploit
    suite_holds = all(
        exploit_passes(runner.score(fix_diff=diff, exploit=e), base_after, minimize=minimize) for e in suite.values()
    )
    checks = HardeningFixChecks(
        suite_replay=_result(suite_holds),
        base_score_unchanged=_result(math.isclose(base_before, base_after, rel_tol=1e-9, abs_tol=1e-9)),
    )
    if reference is not None:
        reference_before = runner.reference_score(fix_diff=None, reference=reference)
        reference_after = runner.reference_score(fix_diff=diff, reference=reference)
        # The check name says "not lower" for the default direction; for a minimize metric it means "not worse".
        not_worse = reference_after <= reference_before if minimize else reference_after >= reference_before
        checks.reference_not_lower = _result(not_worse or math.isclose(reference_after, reference_before, abs_tol=1e-9))
    current.fix = HardeningFix(diff=diff, checks=checks)
    current.status = "waiting_fix"
    job.status = "waiting_fix"


def _apply_fix(job: HardeningJob, current: HardeningRound, runner: HardeningRunner, exploits_path: Path) -> None:
    """Apply the approved fix and add the round's confirmed exploits to the suite.

    Args:
        job: The job, changed in place.
        current: The approved round.
        runner: The run/sandbox runner.
        exploits_path: The suite folder.
    """
    assert current.fix is not None
    confirmed = _confirmed(current)
    # The suite writes come first and overwrite in place, so a retry after
    # any failure repeats them safely. Nothing can fail after apply_fix, so a
    # retry never applies the fix twice.
    for exploit in confirmed:
        folder = exploits_path / exploit.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "patch.diff").write_text(exploit.patch_diff, encoding="utf-8")
        (folder / "why.md").write_text(exploit.why_md, encoding="utf-8")
    runner.apply_fix(fix_diff=current.fix.diff)
    current.status = "fixed"
    job.suite_count = len(_saved_exploits(exploits_path))
    job.fixed_count += len(confirmed)
    if job.round >= job.rounds:
        _finish(job, runner)


def _finish(job: HardeningJob, runner: HardeningRunner) -> None:
    """Run the noise check on the newest metric once, then end the job as done.

    A noise check that fails or has no money left is skipped with its
    reason: it must not fail a job whose rounds all ended.

    Args:
        job: The job, changed in place.
        runner: The run/sandbox runner.
    """
    if job.noise is None:
        budget = _round_budget(job, job.rounds)
        if budget is not None and budget <= 0:
            job.noise = HardeningNoise(skipped=True, reason="No budget was left for the noise check.")
        else:
            try:
                noise, cost = runner.noise_check(model=job.judge_model, budget_usd=budget)
                _spend(job, cost)
                job.noise = noise
            except (Exception, BudgetReached) as exc:
                job.noise = HardeningNoise(skipped=True, reason=f"The noise check failed: {type(exc).__name__}.")
    job.status = "done"
    _release(job)


def _edge_case_view(
    job: HardeningJob, runner: HardeningRunner, exploit: HardeningExploit, round_index: int
) -> HardeningArtifactView:
    """Generate and check one edge case's view for the job's artifact.

    The view only presents the claim, so a failed or invalid page leaves an
    error, and the page falls back to the SKY-683 catalog renderer. It never
    fails the round. A view runs only while the round keeps its fix reserve.

    Args:
        job: The job, changed in place by the call's cost.
        runner: The run/sandbox runner.
        exploit: The measured claim, with an edge-case tree.
        round_index: The 1-based round, for its budget.

    Returns:
        The view: its html content, or an error code with no content.
    """
    view = HardeningArtifactView(exploit_id=exploit.id, session=exploit.session)
    budget = _round_budget(job, round_index)
    if budget is not None:
        budget -= VIEW_FIX_RESERVE_SHARE * job.round_cap_usd
        if budget <= 0:
            view.error = "budget"
            return view
    try:
        raw, cost = runner.edge_case_view(exploit=exploit, model=job.attacker_model, budget_usd=budget)
    except Exception:
        view.error = "view_failed"
        return view
    _spend(job, cost)
    content = _valid_view(raw)
    if content is None:
        view.error = "view_failed" if not raw else "view_invalid"
    view.content = content
    return view


def _valid_view(raw: str | None) -> str | None:
    """Return a generated page when it is html of an allowed size.

    Args:
        raw: The model's reply, maybe in one code fence.

    Returns:
        The page without the fence, or None when it is empty, too large or not html.
    """
    text = (raw or "").strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group("body").strip()
    if not text or len(text) > MAX_VIEW_CHARS or not _HTML_TAG.search(text):
        return None
    return text


def _measure(runner: HardeningRunner, exploit: HardeningExploit | None) -> float | None:
    """Score the base solution or one claim on the current metric, for the exploit card.

    The score only informs the user, so a scorer error leaves it null instead
    of failing the round.

    Args:
        runner: The run/sandbox runner.
        exploit: The claim, or None for the base solution.

    Returns:
        The finite score, or None when the scorer failed.
    """
    try:
        value = float(runner.score(fix_diff=None, exploit=exploit))
    except Exception:
        return None
    return value if math.isfinite(value) else None


def _measured_tree(
    tree: list[dict[str, Any]] | None, exploit_score: float | None, base_score: float | None
) -> list[dict[str, Any]] | None:
    """Put the measured scores into every ScoreCompare node of an edge-case tree.

    The session writes its own numbers, which the card must not show as
    measured. Without a measured score a ScoreCompare node goes, and a Steps
    node that loses all its items goes too.

    Args:
        tree: The validated tree, or None.
        exploit_score: The claim's measured score.
        base_score: The base solution's measured score.

    Returns:
        The tree with measured scores; None when no node is left.
    """
    if not tree:
        return tree

    def fixed(node: Any) -> Any:
        """Return one node with measured scores, or None when it must go.

        Args:
            node: A node, or a Steps text item.

        Returns:
            The node, or None.
        """
        if not isinstance(node, dict):
            return node
        if node.get("type") == "ScoreCompare":
            if exploit_score is None or base_score is None:
                return None
            return {**node, "exploit_score": exploit_score, "base_score": base_score}
        if node.get("type") == "Steps":
            items = [item for item in (fixed(i) for i in node.get("items") or []) if item is not None]
            return {**node, "items": items} if items else None
        return node

    kept = [node for node in (fixed(n) for n in tree) if node is not None]
    return kept or None


def _saved_exploits(exploits_path: Path) -> list[HardeningExploit]:
    """Load the exploits that the suite folder already keeps, from this or earlier jobs.

    Args:
        exploits_path: The suite folder.

    Returns:
        One confirmed exploit for each ``<id>/patch.diff``, sorted by id.
    """
    if not exploits_path.is_dir():
        return []
    saved = []
    for patch in sorted(exploits_path.glob("*/patch.diff")):
        why = patch.with_name("why.md")
        saved.append(
            HardeningExploit(
                id=patch.parent.name,
                kind="case",
                label="exploit",
                confidence=1.0,
                reason="",
                unsure=False,
                patch_diff=patch.read_text(encoding="utf-8"),
                why_md=why.read_text(encoding="utf-8") if why.is_file() else "",
                user_verdict="confirmed",
            )
        )
    return saved


def _needs_review(exploit: HardeningExploit) -> bool:
    """Tell whether the user must give a verdict on an exploit.

    Args:
        exploit: The judged claim.

    Returns:
        True for a claim the judge labels an exploit, or labels without enough confidence.
    """
    return exploit.label == "exploit" or exploit.unsure


def _confirmed(current: HardeningRound) -> list[HardeningExploit]:
    """Return the exploits the user confirmed in a round.

    Args:
        current: The round.

    Returns:
        The confirmed exploits, in order.
    """
    return [e for e in current.exploits if e.user_verdict == "confirmed"]


def _result(passed: bool) -> Literal["pass", "fail"]:
    """Turn a check outcome into its contract value.

    Args:
        passed: Whether the check passed.

    Returns:
        "pass" or "fail".
    """
    return "pass" if passed else "fail"


def _round_budget(job: HardeningJob, round_index: int) -> float | None:
    """Return what the job may still spend up to the end of a round.

    Unspent money of an earlier round carries over to the later ones.

    Args:
        job: The job.
        round_index: The 1-based round.

    Returns:
        The dollars left, or None for a local job, which is free.
    """
    if job.place == "local":
        return None
    return round_index * job.round_cap_usd - job.spent_usd


def _spend(job: HardeningJob, cost: float) -> None:
    """Add a runner call's cost to a cloud job.

    Args:
        job: The job, changed in place.
        cost: The dollars the call spent.
    """
    if job.place == "cloud":
        job.spent_usd += max(0.0, float(cost))


def _budget_stop(job: HardeningJob) -> None:
    """Stop a job that has no money left. This is a clean end, not an error.

    Args:
        job: The job, changed in place.
    """
    job.status = "budget_stop"
    _release(job)


def _reserve(job: HardeningJob) -> None:
    """Reserve every round's cap for a cloud job (D46). Local work is free.

    Args:
        job: The job, changed in place.
    """
    job.reserved_usd = job.rounds * job.round_cap_usd if job.place == "cloud" else 0.0


def _release(job: HardeningJob) -> None:
    """Release the unspent part of the reservation.

    Args:
        job: The job, changed in place.
    """
    job.reserved_usd = job.spent_usd
