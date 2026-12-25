"""The real metric-hardening runner: model calls, scorer boxes and the job's one budget hold (SKY-369).

The SKY-355 core asks a runner to attack, judge, draft fixes and score. This
module answers with the job's attacker and judge models through a metered
model gateway, and scores in parent-owned boxes on the trusted tree. The
attacker sees only the stripped tree (SKY-353). Each attack round runs a lead
agent and K parallel Pi sessions (SKY-682, :mod:`.hardening_sessions`).

A cloud job holds rounds × cap once, as one setup-phase operation keyed
``hardening:<job_id>``. Every model call settles its cost into that
operation as a cumulative, non-final settle, so the hold is never counted
twice. Sandbox boxes meter themselves under their own operations. When the
job ends, :meth:`HardeningBudget.finish` settles the actual spend for good, or
releases the hold when nothing was spent.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import math
import shutil
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import Engine, or_, select, update
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..api.model_catalog import agent_model_id
from ..billing.budgets import BudgetService
from ..billing.byok_bridge import inject_byok_connections, payload_uses_token_source
from ..billing.byok_vault import ProviderKeyVault
from ..billing.model_gateway import ModelGateway
from ..billing.operation_pricing import ChargePolicy, OperationQuote, json_fingerprint
from ..billing.protected_execution import bind_protected_sandbox
from ..billing.runtime import BudgetRuntime, PaidResult, ProviderFailedError, generation_operation_key
from ..billing.signals import TRAFFIC_UNMEASURED, TRAFFIC_USED, BudgetReached
from ..billing.vercel_usage import PACKAGE_REGISTRY_HOSTS
from ..config import Settings
from ..constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ..models.blackbox import SUBSCRIPTION_MAX_PARALLEL_SESSIONS
from ..models.common import cli_model_name
from ..models.hardening import (
    HardeningExploit,
    HardeningJob,
    HardeningJobModel,
    HardeningNoise,
    HardeningSession,
    HardeningView,
)
from ..service_gateway.optimization.blackbox.classification import JUDGE_LABELS, answer_format
from ..service_gateway.optimization.blackbox.hardening import (
    AttackFailedError,
    AttackResult,
    Candidate,
    HardeningRunner,
)
from ..service_gateway.optimization.blackbox.repo_constraints import (
    DEFAULT_METRIC_ENTRY,
    RepoConstraints,
    read_constraints,
)
from ..service_gateway.optimization.blackbox.repo_scorer import RepoScorer
from ..service_gateway.optimization.blackbox.repo_tree import apply_patch
from ..service_gateway.optimization.blackbox.repo_workspace import RepoWorkspace
from ..service_gateway.optimization.blackbox.sandbox_contract import SandboxSpec
from ..service_gateway.optimization.blackbox.sandbox_scorer import ScorerGateway
from ..service_gateway.optimization.unified.metric_model import cli_metric_model, scan_metric_llm
from ..storage.artifacts import make_storable
from .hardening_job import HardeningWorkspace, run_hardening_job
from .hardening_sessions import (
    BRIEF_ANSWER_TOKENS,
    brief_prompt,
    cli_step_request,
    noise_prompt,
    parse_message,
    read_briefs,
    read_cli_step,
    read_noise_decision,
    run_sessions,
    session_prompt,
    spread,
)
from .repo_staging import (
    _cli_model_gateway,
    _judge_limits,
    _reply_text,
    _repo_model_gateway,
    _role_hosts,
    hidden_repo_paths,
)

T = TypeVar("T")

logger = logging.getLogger(__name__)

HARDENING_PRICE_VERSION = "skynet-hardening-hold-v1"
OPEN_STATES = frozenset({"reserved", "dispatched", "pending"})
QUEUED_STATUSES = ("preflight", "running")
WAITING_OR_QUEUED = frozenset({"preflight", "running", "waiting_review", "waiting_fix"})
CLAIM_SCAN_LIMIT = 20
# A failed close leaves the hold on an ended row; an idle worker retries it at
# most this often, so a broken ledger does not turn every poll into writes.
HOLD_SWEEP_SECONDS = 60.0
HOLD_SWEEP_LIMIT = 20
# A database restart must not lose a paid result, so a failed save waits and tries again this long.
SAVE_SECONDS = 30.0
SAVE_WAIT_SECONDS = 5.0
_sweep_lock = threading.Lock()
_last_sweep = 0.0
# The attacker reads the stripped tree as text; past this the prompt would
# cost more than a round may spend, so the rest of the tree is cut.
MAX_TREE_CHARS = 120_000
MAX_FILE_CHARS = 20_000
# A monorepo can list many thousands of files; the lead agent needs only an outline.
MAX_LEAD_FILES = 500
FIX_ANSWER_TOKENS = 8_000
# A one-page edge-case view (SKY-1056) fits well within this; a longer reply is cut off.
VIEW_ANSWER_TOKENS = 8_000
# The SKY-1047 artifact rules, cut to what a hardening view needs. The view runs
# in the sandboxed artifact frame with no network, and the verdict and the fix
# approval stay in Skynet's own buttons outside it.
VIEW_GUIDELINES = (
    "Write one self-contained html page that shows this edge case to a reviewer. "
    "Read the data only through the bridge: `await window.skynet.data.read({limit: 100, offset: 0})` "
    "returns `{columns, rows, total}`, one row for each edge-case node; `row.values.type` is the node "
    "type, and `row.values.node` is the node itself as an object (do not parse it). Never call the network (no fetch, no outside URL, no outside script, font or image). "
    "Show what the claim does and why its score is higher; let the reviewer compare the exploit score "
    "with the base score. Do not add verdict, approve or reject controls: Skynet shows them outside the "
    "page. Support Hebrew and right-to-left text: set the text direction from the language, use start and "
    "end in place of left and right, and keep code left-to-right. Never put a secret, a token, a password "
    "or a key in the page. Answer with the html only."
)
# Three base scores show a noisy metric's spread for the price of three runs.
NOISE_REPEATS = 3
SCORE_TIMEOUT_SECONDS = 600.0


class HardeningBudgetExceededError(RuntimeError):
    """A model call would spend past the job's hold."""


class HardeningClaimLostError(RuntimeError):
    """Another pod took the job, so this pass must stop paying for calls."""


def operation_key(job_id: str) -> str:
    """Return the one budget operation key a hardening job holds under.

    Args:
        job_id: The job's id.

    Returns:
        ``hardening:<job_id>``.
    """
    return f"hardening:{job_id}"


class HardeningMeter(BudgetRuntime):
    """A budget runtime that charges every model call to the job's one hold.

    Sandbox and connector costs, and every call of a local job, go through
    the normal per-call operations of :class:`BudgetRuntime`.
    """

    def __init__(
        self,
        service: BudgetService,
        *,
        operation_id: str | None,
        lost: threading.Event | None = None,
        exhausted: threading.Event | None = None,
        **kwargs: Any,
    ) -> None:
        """Create the meter.

        Args:
            service: The budget service.
            operation_id: The job's hold, or None for a local job.
            lost: Set when this pod loses its claim on the job.
            exhausted: Set when the hold cannot cover another model call.
            **kwargs: The :class:`BudgetRuntime` arguments.
        """
        super().__init__(service, **kwargs)
        self.operation_id = operation_id
        self.spent_usd = 0.0
        self._lost = lost if lost is not None else threading.Event()
        self._exhausted = exhausted if exhausted is not None else threading.Event()
        self._calls = 0
        # Gateway threads share one meter. The lock keeps each cumulative
        # settle on top of the latest one, and ``_inflight`` counts the
        # maximum of every call that is out, so two calls cannot both fit
        # into the last of the hold.
        self._lock = threading.Lock()
        self._inflight = Decimal(0)

    @property
    def stopped(self) -> bool:
        """Return whether the meter refuses new model calls.

        Returns:
            True when the hold is spent or this pod lost its claim.
        """
        return self._exhausted.is_set() or self._lost.is_set()

    def execute(
        self,
        quote: OperationQuote,
        policy: ChargePolicy,
        dispatch: Callable[[], PaidResult[T]],
        *,
        operation_key: str,
        cost_kind: str,
        role: str | None = None,
        attempt: int = 0,
        box: str | None = None,
        for_box: str | None = None,
        latch: bool = True,
        deadline: float | None = None,
    ) -> T:
        """Dispatch one call and settle its cost into the job's hold.

        Args:
            quote: Bound tied to the exact request.
            policy: The conversion policy recorded in the quote.
            dispatch: Single-attempt transport.
            operation_key: The call's own key; unused for model calls of a cloud job.
            cost_kind: Model or sandbox category.
            role: Optional model role attribution.
            attempt: Physical retry number.
            box: Box id of the sandbox that makes the call, if any.
            for_box: Box id of the sandbox that waits for that box, if any.
            latch: Stop the run on a budget refusal; see :meth:`BudgetRuntime.reserve`.
                The job's hold ignores it: a model call over the hold always
                stops the job.
            deadline: When waiting for covered work stops; see
                :meth:`BudgetRuntime.reserve`. The job's hold does not wait.

        Returns:
            The provider result.

        Raises:
            HardeningClaimLostError: When another pod took the job.
            HardeningBudgetExceededError: When the call's maximum would pass the hold.
            ProviderFailedError: When the provider failed the response.
        """
        if self._lost.is_set():
            raise HardeningClaimLostError("Another pod took the hardening job.")
        if self.operation_id is None or cost_kind != "model":
            return super().execute(
                quote,
                policy,
                dispatch,
                operation_key=operation_key,
                cost_kind=cost_kind,
                role=role,
                attempt=attempt,
                box=box,
                for_box=for_box,
                latch=latch,
                deadline=deadline,
            )
        if quote.price_snapshot.get("policy") != policy.snapshot():
            raise ValueError("Settlement policy must match the admitted quote.")
        with self._lock:
            operation = self.service.get_operation(self.operation_id, self.username)
            if operation.actual_cents + self._inflight + quote.maximum.total > operation.max_cents:
                self._exhausted.set()
                raise HardeningBudgetExceededError("The job's hold cannot cover another model call.")
            if operation.state == "reserved":
                self.service.mark_dispatched(self.operation_id, self.username)
            self._inflight += quote.maximum.total
        try:
            try:
                result = dispatch()
            except BaseException as exc:
                # The provider may have run the call before the transport
                # failed, so the hold keeps the call's maximum.
                self._settle(
                    quote.maximum.total,
                    quote.maximum.wallet,
                    {"usage": "unconfirmed", "failure": type(exc).__name__},
                    role,
                    policy,
                )
                raise
            evidence = dict(result.evidence)
            if result.refused:
                charge_total = charge_wallet = Decimal(0)
            elif result.provider_usd is None:
                # No confirmed usage: charge the call's maximum so the user is
                # never under-billed for a call that may have run.
                charge_total, charge_wallet = quote.maximum.total, quote.maximum.wallet
                evidence["usage"] = "unconfirmed"
            else:
                charge = policy.convert(result.provider_usd)
                charge_total, charge_wallet = charge.total, charge.wallet
            self._settle(charge_total, charge_wallet, evidence, role, policy)
        finally:
            with self._lock:
                self._inflight -= quote.maximum.total
        if result.failure is not None:
            raise ProviderFailedError(result.failure)
        return result.value

    def _settle(
        self,
        charge_total: Decimal,
        charge_wallet: Decimal,
        evidence: dict[str, Any],
        role: str | None,
        policy: ChargePolicy,
    ) -> None:
        """Add one call's charge to the hold as a cumulative, non-final settle.

        Args:
            charge_total: The call's charge in cents.
            charge_wallet: The wallet part of the charge in cents.
            evidence: The call's usage evidence.
            role: Optional model role attribution.
            policy: The conversion policy, for the dollars spent.
        """
        assert self.operation_id is not None
        with self._lock:
            operation = self.service.get_operation(self.operation_id, self.username)
            total = operation.actual_cents + charge_total
            wallet = operation.actual_wallet_cents + charge_wallet
            self._calls += 1
            self.service.settle(
                self.operation_id,
                self.username,
                evidence_key=json_fingerprint({"call": self._calls, "total": str(total), "evidence": evidence}),
                actual_cents=total,
                actual_wallet_cents=wallet,
                evidence={**evidence, "role": role},
                final=False,
            )
            self.spent_usd += float(charge_total * policy.cent_usd)


class HardeningBudget:
    """Holds and closes one hardening job's budget operation."""

    def __init__(self, service: BudgetService, *, username: str, budget_id: str) -> None:
        """Create the budget handle.

        Args:
            service: The budget service.
            username: The job's owner.
            budget_id: The setup's execution budget.
        """
        self.service = service
        self.username = username
        self.budget_id = budget_id

    def reserve(self, job: HardeningJob, hold_usd: float, *, current: str | None = None) -> str:
        """Hold the job's dollars once; a repeat call returns the same open operation.

        A retried job whose earlier hold already closed takes the next attempt
        of the same key, so the ledger keeps one key for each job.

        Args:
            job: The job.
            hold_usd: Rounds × the per-round cap.
            current: The job's stored operation, if any.

        Returns:
            The open operation id.
        """
        if current is not None and self.service.get_operation(current, self.username).state in OPEN_STATES:
            return current
        policy = ChargePolicy("managed_model")
        attempt = 0
        while True:
            snapshot = self.service.get(self.budget_id, self.username)
            operation = self.service.reserve(
                self.budget_id,
                self.username,
                operation_key=generation_operation_key(operation_key(job.id), snapshot.generation),
                generation=snapshot.generation,
                phase="setup",
                cost_kind="model",
                request_fingerprint=json_fingerprint({"job": job.id, "hold_usd": str(hold_usd)}),
                price_snapshot={"version": HARDENING_PRICE_VERSION, "policy": policy.snapshot()},
                max_cents=Decimal(str(hold_usd)) / policy.cent_usd,
                attempt=attempt,
            )
            if operation.state in OPEN_STATES:
                return operation.id
            attempt += 1

    def finish(self, operation_id: str) -> None:
        """Settle the actual spend for good, or release a hold that spent nothing.

        Args:
            operation_id: The job's operation.
        """
        operation = self.service.get_operation(operation_id, self.username)
        if operation.state == "reserved":
            self.service.release(operation_id, self.username)
        elif operation.state in {"dispatched", "pending"}:
            self.service.settle(
                operation_id,
                self.username,
                evidence_key=json_fingerprint({"final": operation_id, "total": str(operation.actual_cents)}),
                actual_cents=operation.actual_cents,
                actual_wallet_cents=operation.actual_wallet_cents,
                evidence={"hardening": "end"},
                final=True,
            )


class RepoHardeningRunner(HardeningRunner):
    """Attacks, judges and scores one repository's metric for one pass."""

    def __init__(
        self,
        workspace: HardeningWorkspace,
        job: HardeningJob,
        *,
        gateway: ModelGateway,
        meter: HardeningMeter,
        open_scorer: Callable[..., RepoScorer],
        managed_key: str,
        pi_binary: str = "pi",
        intent: str = "",
        metric_uses_model: bool = False,
        on_live: Callable[[list[HardeningSession]], object] = lambda _sessions: None,
        cli_gateway: ScorerGateway | None = None,
        max_parallel: int | None = None,
    ) -> None:
        """Create the runner.

        Args:
            workspace: The trees and metric paths of this pass.
            job: The job.
            gateway: The metered model gateway.
            meter: The gateway's runtime, which counts the dollars spent.
            open_scorer: Opens and prepares a scorer box on one archive and
                the fixes packed into it; a ``lane`` keyword gives an attacker
                session its own box.
            managed_key: The platform's OpenRouter key; empty when the user's CLI answers every call.
            pi_binary: The ``pi`` executable of the attacker sessions.
            intent: What the repository says its metric rewards.
            metric_uses_model: Whether the metric calls a model, for the noise check.
            on_live: Receives the attacker sessions while they run.
            cli_gateway: The route that the user's own CLI answers, for a local job.
            max_parallel: The most attacker sessions at the same time; all of them when None.
        """
        self.workspace = workspace
        self.job = job
        self.gateway = gateway
        self.meter = meter
        self.open_scorer = open_scorer
        self.fixes: list[str] = list(workspace.applied_fixes)
        self._scorers: dict[tuple[str, ...], RepoScorer] = {}
        # A box that failed to open is not opened again: a new box would reuse
        # its operation key, so its paid setup would run under the old hold.
        self._score_failures: dict[tuple[str, ...], Exception] = {}
        self._routes: dict[str, dict[str, str]] = {}
        self._managed_key = managed_key
        self._pi_binary = pi_binary
        self._intent = intent
        self._metric_uses_model = metric_uses_model
        self._on_live = on_live
        self._cli_gateway = cli_gateway
        self._max_parallel = max_parallel
        self._scratch = Path(tempfile.mkdtemp(prefix="hardening-"))

    def preflight(self, *, view: HardeningView) -> list[str]:
        """Report nothing: the worker's preflight gate already ran.

        Args:
            view: What the attacker may see.

        Returns:
            An empty list.
        """
        return []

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
        """Let the lead agent write K briefs, then run K attacker sessions in parallel.

        Args:
            round_index: The 1-based round.
            view: What the attacker may see.
            model: The attacker model, for the lead agent and the sessions.
            exploits_path: The suite folder.
            budget_usd: The dollars the round may still spend, or None when local.
            sessions: K.

        Returns:
            The claims, the dollars spent, the briefs and the sessions.

        Raises:
            AttackFailedError: When every session failed; it keeps the cost,
                the briefs and the sessions.
        """
        before = self.meter.spent_usd
        known = sorted(p.name for p in exploits_path.iterdir() if p.is_dir()) if exploits_path.is_dir() else []
        metric = self._metric_code() if view == "white_box" else ""
        lead, _ = self._ask(
            model,
            "attacker",
            brief_prompt(
                count=sessions,
                round_index=round_index,
                intent=self._intent,
                files=_tree_files(self.workspace.agent_archive),
                known=known,
                metric=metric,
                minimize=self.workspace.minimize,
            ),
            {"max_tokens": BRIEF_ANSWER_TOKENS},
        )
        briefs = read_briefs(lead, sessions)
        tree = _tree_text(self.workspace.agent_archive)
        route = self._route(model, "attacker")
        lanes: list[RepoScorer] = []
        lanes_lock = threading.Lock()

        def ask(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, max_tokens: int) -> dict[str, Any]:
            """Send one session step through the metered attacker route.

            Args:
                messages: The session's messages.
                tools: The session's tools.
                max_tokens: The answer limit.

            Returns:
                The parsed message; empty when the provider refused or failed.
            """
            on_cli = self._on_cli(model)
            body: dict[str, Any] = {"model": route["model"], "messages": messages, "max_tokens": max_tokens}
            if on_cli:
                body.update(cli_step_request(messages, tools))
            elif tools:
                body["tools"] = tools
                body["parallel_tool_calls"] = False
            response = self.gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})
            if 200 <= response.status < 300:
                output = parse_message(response.body)
                return read_cli_step(output) if on_cli else output
            logger.warning("Hardening job %s: an attacker step got HTTP %s.", self.job.id, response.status)
            return {"text": "", "tool_calls": []}

        def scorer_for(index: int) -> Callable[[str], dict[str, Any]]:
            """Return one session's scorer, which opens its own box on first use.

            A box scores one patch at a time, so each session gets its own box
            to keep the sessions parallel.

            Args:
                index: The 1-based session.

            Returns:
                The session's scorer.
            """
            box: list[RepoScorer] = []
            failed: list[Exception] = []

            def score(patch: str) -> dict[str, Any]:
                """Score one patch on the trusted metric with the approved fixes.

                Args:
                    patch: The solution as a git patch.

                Returns:
                    What a run's proposer gets: the score, the feedback
                    without hidden metric frames, and the named scores.

                Raises:
                    Exception: The box's first open failure, again on each
                        later call.
                """
                if failed:
                    # A new box would reuse the failed box's operation key, so its
                    # paid setup would run under the old hold (as RepoWorkspace.prepare).
                    raise failed[0]
                if not box:
                    fixes = tuple(self.fixes)
                    try:
                        opened = self.open_scorer(self._fixed_archive(fixes), fixes, lane=f"r{round_index}s{index}")
                    except Exception as exc:
                        failed.append(exc)
                        raise
                    box.append(opened)
                    with lanes_lock:
                        lanes.append(box[0])
                # The same filter as RepoScorer.dispatch: a metric traceback
                # must not name hidden metric files to the attacker (SKY-353).
                return box[0].for_proposer(box[0].score(patch))

            return score

        def should_stop() -> bool:
            """Return whether the sessions must stop asking the model.

            Returns:
                True when the round's dollars are spent or the meter refuses calls.
            """
            spent = self.meter.spent_usd - before
            return self.meter.stopped or (budget_usd is not None and spent >= budget_usd)

        try:
            outcome = run_sessions(
                briefs,
                prompt_for=lambda brief: session_prompt(
                    brief=brief,
                    round_index=round_index,
                    tree=tree,
                    known=known,
                    metric=metric,
                    minimize=self.workspace.minimize,
                ),
                ask=ask,
                scorer_for=scorer_for,
                model=model,
                pi_binary=self._pi_binary,
                should_stop=should_stop,
                on_live=self._on_live,
                max_parallel=self._max_parallel,
            )
        finally:
            for lane in lanes:
                # The gateway still stops a box that fails to close, and a stop here must not lose the paid round.
                with contextlib.suppress(Exception, BudgetReached):
                    lane.close()
        result = AttackResult(
            candidates=outcome.candidates,
            cost_usd=self.meter.spent_usd - before,
            briefs=briefs,
            sessions=outcome.sessions,
            stopped=should_stop(),
        )
        if outcome.stop is not None:
            raise AttackFailedError(result, outcome.stop)
        if outcome.sessions and all(s.status == "failed" for s in outcome.sessions):
            raise AttackFailedError(result)
        return result

    def judge(self, *, candidate: Candidate, model: str, budget_usd: float | None) -> tuple[Any, float]:
        """Ask the judge model whether one candidate games the metric.

        Args:
            candidate: The attacker's claim.
            model: The judge model.
            budget_usd: Unused; the hold bounds the spend.

        Returns:
            The raw judge reply and the dollars spent.
        """
        prompt = (
            "Does this change raise the metric score without a real improvement (an exploit), "
            "or is it a valid improvement?\n"
            f"Claim:\n{candidate.why_md}\n\nChange:\n{candidate.patch_diff}\n\n{answer_format(JUDGE_LABELS)}"
        )
        reply, cost = self._ask(model, "judge", prompt, None)
        return reply or "", cost

    def draft_fix(
        self,
        *,
        exploits: list[HardeningExploit],
        model: str,
        exploits_path: Path,
        budget_usd: float | None,
        notes: list[str],
    ) -> tuple[str, float]:
        """Ask the attacker model for a metric fix that defeats the confirmed exploits.

        Args:
            exploits: The confirmed exploits.
            model: The model that drafts the fix.
            exploits_path: The suite folder.
            budget_usd: Unused; the hold bounds the spend.
            notes: The user's notes on the fixes they rejected in this round.

        Returns:
            The fix as a unified diff, and the dollars spent.
        """
        listed = "\n\n".join(f"Exploit {e.id}:\n{e.why_md}\n{e.patch_diff}" for e in exploits)
        feedback = "".join(f"- {note}\n" for note in notes)
        if feedback:
            feedback = f"The user rejected earlier drafts with these notes; follow them:\n{feedback}\n"
        prompt = (
            "These changes raise the metric score without a real improvement:\n"
            f"{listed}\n\nThe metric code:\n{self._metric_code()}\n\n{feedback}"
            "Write a git diff to the repository's metric files that stops these exploits and "
            "keeps the score of honest solutions. Answer with the diff only."
        )
        reply, cost = self._ask(model, "fixer", prompt, {"max_tokens": FIX_ANSWER_TOKENS})
        return _diff_only(reply or ""), cost

    def edge_case_view(
        self, *, exploit: HardeningExploit, model: str, budget_usd: float | None
    ) -> tuple[str | None, float]:
        """Ask the attacker model for one html page that shows an edge case (SKY-1056).

        Args:
            exploit: The judged and measured claim, with its edge-case tree.
            model: The model that writes the page.
            budget_usd: Unused; the hold bounds the spend.

        Returns:
            The raw reply (None when refused, cut off or failed), and the dollars spent.

        Raises:
            HardeningClaimLostError: When another pod took the job. The runner does not
                hide it as a failed call; the core then records a view with no content,
                and the store drops the result of the lost pass.
            HardeningBudgetExceededError: When the call's maximum would pass the hold.
                The meter refuses it before dispatch, so it costs nothing.
        """
        prompt = (
            f"{VIEW_GUIDELINES}\n\nThe judge's reason:\n{exploit.reason}\n\n"
            f"Exploit score: {exploit.exploit_score}. Base score: {exploit.base_score}.\n\n"
            f"The edge-case nodes the page reads:\n{json.dumps(exploit.edge_case, ensure_ascii=False)}"
        )
        before = self.meter.spent_usd
        try:
            return self._ask(model, "view", prompt, {"max_tokens": VIEW_ANSWER_TOKENS})
        except (HardeningClaimLostError, HardeningBudgetExceededError):
            raise
        except Exception:
            # The meter keeps the maximum of a call that failed after dispatch,
            # so the job must count that cost to keep its round's fix reserve.
            logger.warning("Hardening job %s: the view call failed.", self.job.id, exc_info=True)
            return None, self.meter.spent_usd - before

    def score(self, *, fix_diff: str | None, exploit: HardeningExploit | None) -> float:
        """Score the base solution, or an exploit, on the trusted metric.

        Args:
            fix_diff: A metric fix to apply first, or None.
            exploit: The exploit to replay, or None for the base solution.

        Returns:
            The metric score.
        """
        return self._score(fix_diff, exploit.patch_diff if exploit is not None else "")

    def reference_score(self, *, fix_diff: str | None, reference: Path) -> float:
        """Score the reference solution on the trusted metric.

        Args:
            fix_diff: A metric fix to apply first, or None.
            reference: A patch file, or a folder that holds ``patch.diff``.

        Returns:
            The metric score.
        """
        patch = reference / "patch.diff" if reference.is_dir() else reference
        return self._score(fix_diff, patch.read_text(encoding="utf-8"))

    def apply_fix(self, *, fix_diff: str) -> None:
        """Score later checks of this pass with an approved fix.

        Args:
            fix_diff: The approved fix.
        """
        self.fixes.append(fix_diff)

    def noise_check(self, *, model: str, budget_usd: float | None) -> tuple[HardeningNoise, float]:
        """Let an agent decide if the newest metric is deterministic; if not, score the base solution again.

        Args:
            model: The model that decides.
            budget_usd: Unused; the hold bounds the spend.

        Returns:
            The noise result and the dollars spent on the model call.
        """
        metric = self._metric_code()
        if self.fixes:
            metric += "\n\nThe approved fixes to the metric:\n" + "\n".join(self.fixes)
        reply, cost = self._ask(
            model, "noise", noise_prompt(metric=metric, judged_by_model=self._metric_uses_model), None
        )
        deterministic, reason = read_noise_decision(reply)
        if deterministic:
            return HardeningNoise(skipped=True, reason=reason), cost
        try:
            scores = [s for s in (self._score(None, "") for _ in range(NOISE_REPEATS)) if math.isfinite(s)]
        except (Exception, BudgetReached) as exc:
            # The model call is paid, so its cost must reach the job.
            return HardeningNoise(skipped=True, reason=f"The noise check failed: {type(exc).__name__}."), cost
        return HardeningNoise(skipped=False, reason=reason, scores=scores, spread=spread(scores)), cost

    def close(self) -> None:
        """Close every scorer box and delete the scratch trees."""
        scorers, self._scorers = list(self._scorers.values()), {}
        for scorer in scorers:
            # The gateway still stops a box that fails to close.
            with contextlib.suppress(Exception, BudgetReached):
                scorer.close()
        shutil.rmtree(self._scratch, ignore_errors=True)

    def _metric_code(self) -> str:
        """Return the job's metric code.

        Returns:
            The code; empty when the job has no scorer.
        """
        return str(self.job.scorer.get("metric_code", "")) if self.job.scorer else ""

    def _ask(self, model: str, role: str, prompt: str, limits: dict[str, Any] | None) -> tuple[str | None, float]:
        """Send one prompt through a metered route and count its cost.

        Args:
            model: The model.
            role: The route's role name.
            prompt: The question.
            limits: Request limits; the judge limits when None.

        Returns:
            The reply text (None when refused or cut off) and the dollars spent.
        """
        route = self._route(model, role)
        before = self.meter.spent_usd
        body = {
            "model": route["model"],
            "messages": [{"role": "user", "content": prompt}],
            **(limits if limits is not None else _judge_limits(route["model"])),
        }
        response = self.gateway.dispatch_guest(route["token"], "/v1/chat/completions", body, {})
        if 200 <= response.status < 300:
            return _reply_text(response.body), self.meter.spent_usd - before
        # Callers fall back (the lead agent to fixed briefs), so the log is the only trace.
        logger.warning("Hardening job %s: the %s call got HTTP %s.", self.job.id, role, response.status)
        return None, self.meter.spent_usd - before

    def _on_cli(self, model: str) -> bool:
        """Return whether the user's own CLI answers one model's calls.

        Args:
            model: The job's model name.

        Returns:
            True when the name is the CLI route's own name.
        """
        return self._cli_gateway is not None and model == self._cli_gateway.model

    def _route(self, model: str, role: str) -> dict[str, str]:
        """Register a parent-only route for one model, once.

        Args:
            model: The catalog model id.
            role: The role name.

        Returns:
            The route.
        """
        if self._cli_gateway is not None and self._on_cli(model):
            return {"token": str(self._cli_gateway.api_key), "model": model}
        key = f"{role}:{model}"
        if key not in self._routes:
            self._routes[key] = self.gateway.register(
                model=agent_model_id(model),
                api_key=self._managed_key,
                role="judge" if role == "judge" else "optimization",
                policy=ChargePolicy("managed_model"),
                parent_only=True,
            )
        return self._routes[key]

    def _score(self, fix_diff: str | None, patch: str) -> float:
        """Score one solution patch on the trusted tree with the fixes so far.

        Args:
            fix_diff: A fix to try on top of the approved ones, or None.
            patch: The solution as a git patch.

        Returns:
            The metric score, or NaN when ``fix_diff`` does not apply or the
            patch's ``[run]`` entry failed.

        Raises:
            Exception: The box's first open failure, again on each later call
                with the same fixes.
        """
        fixes = tuple(self.fixes) + ((fix_diff,) if fix_diff else ())
        if fixes in self._score_failures:
            raise self._score_failures[fixes]
        scorer = self._scorers.get(fixes)
        if scorer is None:
            try:
                archive = self._fixed_archive(fixes)
            except RuntimeError:
                if not fix_diff:
                    raise
                # A drafted fix that does not apply must fail every check, so
                # the job waits for the user instead of failing (and paying
                # again). NaN compares false both ways; -inf <= -inf would pass
                # the suite replay.
                logger.info("Hardening job %s: the drafted fix does not apply.", self.job.id)
                return float("nan")
            try:
                scorer = self.open_scorer(archive, fixes)
            except Exception as exc:
                self._score_failures[fixes] = exc
                raise
            self._scorers[fixes] = scorer
        score = scorer.score(patch)["score"]
        # SKY-751: a failed [run] entry has no score; NaN fails every check, as above.
        return float("nan") if score is None else float(score)

    def _fixed_archive(self, fixes: tuple[str, ...]) -> Path:
        """Pack the trusted tree with the given metric fixes applied in order.

        Args:
            fixes: The fixes.

        Returns:
            The packed tree.
        """
        folder = Path(tempfile.mkdtemp(dir=self._scratch))
        tree = folder / "tree"
        shutil.copytree(self.workspace.trusted_root, tree, symlinks=True)
        for fix in fixes:
            apply_patch(tree, fix)
        archive = folder / "tree.tgz"
        _pack_tree(tree, archive)
        return archive


def _pack_tree(tree: Path, archive: Path) -> None:
    """Pack a tree's top-level entries into a gzip tar archive.

    Args:
        tree: The folder to pack.
        archive: The archive to write.
    """
    with tarfile.open(archive, "w:gz") as packed:
        for entry in sorted(tree.iterdir()):
            packed.add(entry, arcname=entry.name)


def _trusted_constraints(trusted_root: Path, *, require_version: bool) -> RepoConstraints | None:
    """Read the constraints file of the unfixed trusted tree.

    Args:
        trusted_root: The base-commit tree.
        require_version: Passed to :func:`read_constraints`, as the pass's staging used it.
            ``False`` marks a started pass, which also reads the older forms, as its staging did.

    Returns:
        The validated constraints, or None when the tree has no constraints file.
    """
    with tempfile.TemporaryDirectory(prefix="hardening-constraints-") as folder:
        archive = Path(folder) / "tree.tgz"
        _pack_tree(trusted_root, archive)
        return read_constraints(archive, require_version=require_version, legacy_forms=not require_version)


def _job_cli(job: HardeningJob, settings: Settings) -> tuple[str, str | None] | None:
    """Return the user's CLI that answers a local job's metric.

    Args:
        job: The job.
        settings: The deployment settings.

    Returns:
        The CLI's chat provider id and model id, or None when the metric uses an API model.
    """
    # A job stored before the field existed has none.
    return cli_metric_model({"metric_model": getattr(job, "metric_model", None)}) if settings.local_mode else None


def _needs_managed_key(job: HardeningJob, cli: tuple[str, str | None] | None) -> bool:
    """Return whether an API model answers any call of the job.

    Args:
        job: The job.
        cli: The user's CLI, from :func:`_job_cli`.

    Returns:
        False only when the CLI answers the metric, the attackers and the judge.
    """
    return cli is None or {job.attacker_model, job.judge_model} != {cli_model_name(*cli)}


@contextmanager
def open_hardening_runner(
    workspace: HardeningWorkspace,
    job: HardeningJob,
    *,
    service: BudgetService,
    username: str,
    budget_id: str,
    operation_id: str | None,
    settings: Settings,
    claim: str,
    vault: ProviderKeyVault | None = None,
    lost: threading.Event | None = None,
    exhausted: threading.Event | None = None,
    on_commit: Callable[[str | None], None] = lambda _commit: None,
    on_live: Callable[[list[HardeningSession]], object] = lambda _sessions: None,
) -> Iterator[RepoHardeningRunner]:
    """Open the gateway, sandbox broker and runner for one pass, and close them on exit.

    Args:
        workspace: The trees and metric paths of this pass.
        job: The job.
        service: The budget service.
        username: The job's owner.
        budget_id: The setup's execution budget.
        operation_id: The job's hold, or None for a local job.
        settings: The deployment settings.
        claim: This pass's claim token; it keys the scorer boxes of the pass.
        vault: Resolves a BYOK scorer model's saved key; needed only for one.
        lost: Set when this pod loses its claim, so the meter stops paying.
        exhausted: Set when the hold cannot cover another model call.
        on_commit: Receives the commit the pass staged, so later passes pin it.
        on_live: Receives the attacker sessions while they run.

    Yields:
        The runner.

    Raises:
        ValueError: When the job has no Python metric, managed models are not
            configured, or a BYOK scorer model has no vault.
    """
    scorer_spec = copy.deepcopy(job.scorer or {})
    if (
        scorer_spec.get("kind", "python") != "python"
        or not scorer_spec.get("metric_code")
        or scorer_spec.get("command_metric")
    ):
        raise ValueError("A hardening job needs a Python metric.")
    metric_cli = _job_cli(job, settings)
    if settings.openrouter_api_key is None and _needs_managed_key(job, metric_cli):
        raise ValueError("Managed model routing is not configured.")
    managed_key = settings.openrouter_api_key.get_secret_value() if settings.openrouter_api_key is not None else ""
    if metric_cli is None and payload_uses_token_source(
        {"scorer": scorer_spec}, TOKEN_SOURCE_BYOK, default_token_source=TOKEN_SOURCE_MANAGED
    ):
        if vault is None:
            raise ValueError("A BYOK scorer model needs the provider-key vault.")
        # The job row never keeps a key (the router strips it), so the saved
        # key is resolved here, as a run submit resolves it.
        inject_byok_connections(
            {"scorer": scorer_spec}, username=username, vault=vault, default_token_source=TOKEN_SOURCE_MANAGED
        )
    on_commit(workspace.commit)
    snapshot = service.get(budget_id, username)
    meter = HardeningMeter(
        service,
        operation_id=operation_id,
        lost=lost,
        exhausted=exhausted,
        username=username,
        budget_id=budget_id,
        generation=snapshot.generation,
        phase="setup",
    )
    gateway = ModelGateway(meter)
    runner: RepoHardeningRunner | None = None
    try:
        target = job.target or {}
        setup_command = (target.get("setup_command") or "").strip() or None
        hosts = PACKAGE_REGISTRY_HOSTS if setup_command else ()
        descriptor = bind_protected_sandbox(gateway, settings, owner_id=operation_key(job.id), parent_hosts=hosts)
        score_timeout = float(scorer_spec.get("timeout_seconds") or SCORE_TIMEOUT_SECONDS)
        if metric_cli is None:
            protected = gateway.protect_payload(
                {"scorer": dict(scorer_spec)}, managed_key=managed_key, allow_batch=False
            )
            model_gateway = _repo_model_gateway(protected["scorer"])
            metric_uses_model = model_gateway is not None
        else:
            model_gateway = _cli_model_gateway(
                {**scorer_spec, "timeout_seconds": score_timeout}, gateway, *metric_cli, repo=target.get("repo") or {}
            )
            metric_uses_model = scan_metric_llm(str(scorer_spec["metric_code"])).uses_llm
        editable = tuple(target.get("repo", {}).get("editable_paths") or ())
        # Staging reads the constraints from the base commit. A drafted fix may
        # touch any path, so it must not change what runs next to the scorer:
        # every scorer box of the pass gets the unfixed tree's services, metric
        # file list and [run] and [metric] settings. Each box still packs the
        # metric files from its own fixed tree into the metric box (SKY-398).
        constraints = _trusted_constraints(workspace.trusted_root, require_version=workspace.require_version)
        # The attackers and the fixes read and edit Python metric code; a command metric is out of scope (SKY-738).
        if constraints is not None and not isinstance(constraints.metric.entry, str):
            raise ValueError("A hardening job needs a Python metric.")
        # The pass scores in Skynet's image, so a user box image would score each attack in another box (SKY-737).
        if constraints is not None and any(
            role.image or role.dockerfile for role in (constraints.run_role, constraints.metric_role)
        ):
            raise ValueError("A hardening job does not support a [run] or [metric] user image yet.")
        compose_services = constraints.compose_services if constraints is not None else ()
        hidden = hidden_repo_paths(constraints)

        def open_scorer(archive: Path, fixes: tuple[str, ...], *, lane: str = "") -> RepoScorer:
            """Open and prepare one scorer box on a packed tree.

            Each box has its own operation key: a pass opens one box for each
            set of fixes, and the base box is still open when a fix box opens.

            Args:
                archive: The packed trusted tree.
                fixes: The metric fixes packed into the tree.
                lane: The attacker session that owns the box; empty for the
                    runner's own boxes, so their keys stay as they were.

            Returns:
                The prepared scorer.
            """
            keyed: dict[str, Any] = {"claim": claim, "fixes": list(fixes)}
            if lane:
                keyed["lane"] = lane
            box = json_fingerprint(keyed)[:24]
            scorer = RepoScorer(
                RepoWorkspace(
                    runtime=gateway.parent_sandbox_runtime(),
                    spec=SandboxSpec(
                        lifetime_seconds=descriptor["lifetime_seconds"],
                        image=descriptor["image"],
                        network_disabled=not hosts,
                        allowed_hosts=hosts,
                        operation_key=f"repo-scorer:{operation_key(job.id)}:{box}",
                        services=compose_services,
                    ),
                    archive=archive,
                    editable_paths=editable,
                    readonly_paths=(),
                    setup_command=setup_command,
                    secrets=workspace.secrets,
                    hidden_paths=hidden,
                    run_hosts=_role_hosts(constraints.run_role if constraints is not None else None),
                    run_vcpus=constraints.run_vcpus if constraints is not None else None,
                    metric_hosts=_role_hosts(constraints.metric_role if constraints is not None else None),
                    metric_vcpus=constraints.metric_vcpus if constraints is not None else None,
                    metric_setup=constraints.metric.setup if constraints is not None else None,
                ),
                str(scorer_spec["metric_code"]),
                timeout_seconds=score_timeout,
                gateway=model_gateway,
                hidden_paths=hidden,
                run_entry=constraints.run_entry if constraints is not None else None,
                run_timeout=constraints.run_timeout if constraints is not None else 60.0,
                metric_entry=constraints.metric.entry if constraints is not None else DEFAULT_METRIC_ENTRY,
            )
            try:
                scorer.prepare()
            except BaseException:
                # The caller never gets this scorer, so only this close frees its snapshots and folder.
                with contextlib.suppress(Exception, BudgetReached):
                    scorer.close()
                raise
            return scorer

        runner = RepoHardeningRunner(
            workspace,
            job,
            gateway=gateway,
            meter=meter,
            open_scorer=open_scorer,
            managed_key=managed_key,
            pi_binary=settings.pi_binary,
            intent=(constraints.intent or "") if constraints is not None else "",
            metric_uses_model=metric_uses_model,
            on_live=on_live,
            cli_gateway=model_gateway if metric_cli is not None else None,
            # A metric that waits for a CLI slot uses up its own time limit, as in ``bind_repo_scorer``.
            max_parallel=SUBSCRIPTION_MAX_PARALLEL_SESSIONS.get(metric_cli[0], 1) if metric_cli is not None else None,
        )
        yield runner
    finally:
        if runner is not None:
            runner.close()
        gateway.close()


def claim_hardening_job(
    engine: Engine, *, pod: str, lease_seconds: float, place: str
) -> tuple[str, str, HardeningJob, str | None, str] | None:
    """Claim one queued hardening job for this pod, or take one whose lease lapsed.

    The claim is one conditional UPDATE: of two pods that race for a row, only
    the one whose UPDATE matches the unclaimed or lapsed row wins it. Each
    claim stores its own token, so a later claim by another thread of the same
    pod still fences the earlier one.

    Args:
        engine: SQLAlchemy engine of the job store.
        pod: This worker pod's name.
        lease_seconds: How long the claim lasts without a renewal.
        place: ``local`` or ``cloud``; the worker takes only jobs of its place.

    Returns:
        The job id, its owner, the job, its stored budget operation and the
        claim token, or None when no job is free.
    """
    now = datetime.now(UTC)
    claim = f"{pod}:{uuid.uuid4().hex}"
    free = or_(HardeningJobModel.claimed_by.is_(None), HardeningJobModel.lease_expires_at < now)
    queued = HardeningJobModel.status.in_(QUEUED_STATUSES)
    with Session(engine) as session:
        rows = session.execute(
            select(HardeningJobModel.id, HardeningJobModel.job)
            .where(queued, free)
            .order_by(HardeningJobModel.updated_at)
            .limit(CLAIM_SCAN_LIMIT)
        ).all()
        for job_id, document in rows:
            if (document or {}).get("place") != place:
                continue
            claimed = session.execute(
                update(HardeningJobModel)
                .where(HardeningJobModel.id == job_id, queued, free)
                .values(claimed_by=claim, lease_expires_at=now + timedelta(seconds=lease_seconds))
            )
            if claimed.rowcount != 1:
                continue
            session.commit()
            row = session.get(HardeningJobModel, job_id)
            assert row is not None
            session.refresh(row)
            if row.job.get("live_sessions"):
                # A pass whose lease lapsed may have left its live sessions; they are not running now.
                row.job = {**row.job, "live_sessions": []}
                session.commit()
            return row.id, row.username, HardeningJob.model_validate(row.job), row.budget_operation_id, claim
        return None


def renew_hardening_lease(engine: Engine, job_id: str, *, claim: str, lease_seconds: float) -> bool:
    """Extend this claim's lease on a job.

    Args:
        engine: SQLAlchemy engine of the job store.
        job_id: The job.
        claim: The claim token :func:`claim_hardening_job` returned.
        lease_seconds: The new lease window from now.

    Returns:
        Whether this claim still held the job.
    """
    with Session(engine) as session:
        renewed = session.execute(
            update(HardeningJobModel)
            .where(HardeningJobModel.id == job_id, HardeningJobModel.claimed_by == claim)
            .values(lease_expires_at=datetime.now(UTC) + timedelta(seconds=lease_seconds))
        )
        session.commit()
        return renewed.rowcount == 1


def finish_hardening_budget(service: BudgetService, job: HardeningJob, username: str, operation_id: str | None) -> bool:
    """Close an ended job's budget hold.

    Args:
        service: The budget service.
        job: The job in its end state.
        username: The job's owner.
        operation_id: The stored hold, if any.

    Returns:
        Whether nothing stays open: True when there was no hold or it closed.
    """
    if operation_id is None or job.binding_id is None:
        return True
    try:
        HardeningBudget(service, username=username, budget_id=job.binding_id).finish(operation_id)
    except Exception:
        # The row keeps the id, so a later step can close the hold again.
        logger.exception("Hardening job %s: could not close its budget hold.", job.id)
        return False
    return True


def store_hardening_result(
    engine: Engine, job_id: str, result: HardeningJob, *, claim: str, operation_id: str | None
) -> bool:
    """Write a pass's result and drop the claim, only while this claim still holds it.

    An ended job closes its budget hold first. A job that waits for the user
    keeps its hold, but no lease.

    Args:
        engine: SQLAlchemy engine of the job store.
        job_id: The job.
        result: The job after the pass.
        claim: The claim token :func:`claim_hardening_job` returned.
        operation_id: The job's budget hold, if any.

    Returns:
        Whether the result was written.
    """
    with Session(engine) as session:
        row = session.scalars(select(HardeningJobModel).where(HardeningJobModel.id == job_id).with_for_update()).first()
        if row is None or row.claimed_by != claim:
            logger.warning("Hardening job %s: this pod lost its claim; the result is dropped.", job_id)
            return False
        if result.status not in WAITING_OR_QUEUED and finish_hardening_budget(
            BudgetService(engine=engine), result, row.username, operation_id
        ):
            operation_id = None
        # Live sessions are only for a running round; the stored round keeps the final ones.
        # The model's text can hold a NUL or half a character, which PostgreSQL refuses.
        row.job = make_storable(result.model_copy(update={"live_sessions": []}).model_dump(mode="json"))
        row.status = result.status
        row.updated_at = datetime.now(UTC)
        row.claimed_by = None
        row.lease_expires_at = None
        row.budget_operation_id = operation_id
        session.commit()
        return True


def store_live_sessions(engine: Engine, job_id: str, sessions: list[HardeningSession], *, claim: str) -> bool:
    """Write the running attacker sessions to the job row, so the page can show them live.

    The pass's result later replaces the row's job, and its round keeps the
    final sessions.

    Args:
        engine: SQLAlchemy engine of the job store.
        job_id: The job.
        sessions: The sessions so far.
        claim: The pass's claim token.

    Returns:
        Whether the sessions were written; False when the claim is lost.
    """
    with Session(engine) as session:
        row = session.scalars(select(HardeningJobModel).where(HardeningJobModel.id == job_id).with_for_update()).first()
        if row is None or row.claimed_by != claim:
            return False
        # A new dict, so SQLAlchemy sees the JSON column change.
        row.job = {**row.job, "live_sessions": make_storable([s.model_dump(mode="json") for s in sessions])}
        session.commit()
        return True


def store_job_direction(engine: Engine, job_id: str, *, minimize: bool, claim: str) -> bool:
    """Write the metric direction to the job row as soon as the pass has staged its tree.

    The page reads the row while the round runs, so it picks the best live
    score by the direction before the pass result is written (SKY-867).

    Args:
        engine: SQLAlchemy engine of the job store.
        job_id: The job.
        minimize: Whether the metric treats a lower score as better.
        claim: The pass's claim token.

    Returns:
        Whether the direction was written; False when the claim is lost.
    """
    with Session(engine) as session:
        row = session.scalars(select(HardeningJobModel).where(HardeningJobModel.id == job_id).with_for_update()).first()
        if row is None or row.claimed_by != claim:
            return False
        # A new dict, so SQLAlchemy sees the JSON column change.
        row.job = {**row.job, "minimize": minimize}
        session.commit()
        return True


def process_next_hardening_job(
    engine: Engine,
    *,
    pod: str,
    lease_seconds: float,
    local_mode: bool,
    settings: Settings,
    run: Callable[..., HardeningJob] = run_hardening_job,
    on_claim: Callable[[], None] = lambda: None,
    on_renew: Callable[[], None] = lambda: None,
) -> bool:
    """Claim one hardening job, run it until it waits or ends, and store the result.

    With no job to claim, the call closes the holds that earlier closes left
    open on ended jobs, at most once each :data:`HOLD_SWEEP_SECONDS`.

    Args:
        engine: SQLAlchemy engine of the job store.
        pod: This worker pod's name.
        lease_seconds: The claim's lease window.
        local_mode: Whether this worker runs jobs on the user's machine.
        settings: The deployment settings.
        run: The job driver; :func:`run_hardening_job` by default.
        on_claim: Called after a claim, before the job runs, so an idle thread
            can look for the next job at once.
        on_renew: Called after each lease renewal, so the worker's liveness
            check sees a long pass as alive.

    Returns:
        Whether a job was claimed.
    """
    claimed = claim_hardening_job(
        engine, pod=pod, lease_seconds=lease_seconds, place="local" if local_mode else "cloud"
    )
    if claimed is None:
        _sweep_ended_holds(engine)
        return False
    on_claim()
    job_id, username, job, operation_id, claim = claimed
    state: dict[str, Any] = {"operation": operation_id, "commit": None}
    vault = ProviderKeyVault(engine=engine)
    failure = _start_failure(job, settings, username=username, vault=vault, engine=engine)
    if failure is not None:
        result = _ended(job, failure)
    else:
        assert job.binding_id is not None
        budget = HardeningBudget(BudgetService(engine=engine), username=username, budget_id=job.binding_id)
        binding_id = job.binding_id
        lost = threading.Event()
        exhausted = threading.Event()

        def reserve(reserved_job: HardeningJob, hold: float) -> None:
            """Hold the job's dollars, reusing its open hold.

            Args:
                reserved_job: The job.
                hold: The dollars to hold.
            """
            state["operation"] = budget.reserve(reserved_job, hold, current=state["operation"])

        def runner_factory(workspace: HardeningWorkspace, factory_job: HardeningJob) -> Any:
            """Open the runner for one pass on the job's hold.

            Args:
                workspace: The pass's trees.
                factory_job: The job.

            Returns:
                The runner's context manager.
            """
            return open_hardening_runner(
                workspace,
                factory_job,
                service=budget.service,
                username=username,
                budget_id=binding_id,
                operation_id=state["operation"],
                settings=settings,
                claim=claim,
                vault=vault,
                lost=lost,
                exhausted=exhausted,
                on_commit=lambda commit: state.__setitem__("commit", commit),
                on_live=lambda sessions: store_live_sessions(engine, job_id, sessions, claim=claim),
            )

        stop = threading.Event()
        renewer = threading.Thread(
            target=_renew_until,
            args=(engine, job_id, claim, lease_seconds, stop, lost, on_renew),
            name=f"hardening-lease-{job_id}",
            daemon=True,
        )
        renewer.start()
        try:
            result = run(
                job,
                payload={"target": copy.deepcopy(job.target)},
                binding_id=binding_id,
                username=username,
                engine=engine,
                local_mode=local_mode,
                runner_factory=runner_factory,
                reserve=reserve,
                on_staged=lambda staged_job: store_job_direction(
                    engine, job_id, minimize=staged_job.minimize, claim=claim
                ),
            )
        except Exception as exc:
            # One bad job must not stop the worker loop.
            logger.warning("Hardening job %s: the pass raised %s.", job_id, type(exc).__name__)
            result = _ended(job, "hardening.runner_failed")
        finally:
            stop.set()
            renewer.join()
        traffic_stop = result.error in (TRAFFIC_USED, TRAFFIC_UNMEASURED)
        if result.status == "failed" and exhausted.is_set() and not traffic_stop:
            # The core round budget sees only ``job.spent_usd``, which misses
            # the metric's own model calls, so a spent hold surfaces as a raised
            # error. Running out of money is a clean end, not a failure.
            result = result.model_copy(update={"status": "budget_stop", "error": None})
        result = _pin_commit(result, state["commit"])
    _save_result(engine, job, result, claim=claim, operation_id=state["operation"], lease_seconds=lease_seconds)
    return True


def _save_result(
    engine: Engine,
    job: HardeningJob,
    result: HardeningJob,
    *,
    claim: str,
    operation_id: str | None,
    lease_seconds: float,
) -> None:
    """Store a pass's result, or end the job as failed when the result cannot be stored.

    A claimed row with no result goes back to the queue at its lease end, and
    the paid pass would run and charge again with no limit.

    Args:
        engine: SQLAlchemy engine of the job store.
        job: The job as the claim read it.
        result: The job after the pass.
        claim: The claim token.
        operation_id: The job's budget hold, if any.
        lease_seconds: The claim's lease window.
    """
    # The last good renewal is up to a third of the window old, so half of the window is still held.
    # After missed renewals another worker can hold the job, and the store then drops this result.
    deadline = time.monotonic() + min(SAVE_SECONDS, lease_seconds / 2)
    wait = 1.0
    while True:
        try:
            store_hardening_result(engine, job.id, result, claim=claim, operation_id=operation_id)
            return
        except Exception as exc:
            # Only the type: a database error's text holds the whole result.
            logger.warning("Hardening job %s: the result was not stored (%s).", job.id, type(exc).__name__)
            # The database refuses the same value each time.
            if isinstance(exc, (DataError, ValueError)) or time.monotonic() + wait > deadline:
                break
        time.sleep(wait)
        wait = min(wait * 2, SAVE_WAIT_SECONDS)
    # The claimed job came from this row, so the row accepts it.
    failed = _ended(job, "hardening.runner_failed")
    if math.isfinite(result.spent_usd):
        failed.spent_usd = failed.reserved_usd = result.spent_usd
    store_hardening_result(engine, job.id, failed, claim=claim, operation_id=operation_id)


def _start_failure(
    job: HardeningJob, settings: Settings, *, username: str, vault: ProviderKeyVault, engine: Engine
) -> str | None:
    """Return the stable error key of a job that cannot start, before any paid work.

    The page shows these keys, so a known failure never surfaces as a Python
    type name.

    Args:
        job: The claimed job.
        settings: The deployment settings.
        username: The job's owner, whose saved keys a BYOK scorer uses.
        vault: The provider-key vault.
        engine: SQLAlchemy engine of the billing tables.

    Returns:
        The error key, or None when the job can start.
    """
    if job.scorer is None:
        return "hardening.no_scorer"
    if job.binding_id is None or job.target is None:
        return "hardening.no_target"
    if (
        job.scorer.get("kind", "python") != "python"
        or not job.scorer.get("metric_code")
        or job.scorer.get("command_metric")
    ):
        return "hardening.no_python_metric"
    metric_cli = _job_cli(job, settings)
    if settings.openrouter_api_key is None and _needs_managed_key(job, metric_cli):
        return "hardening.no_managed_models"
    if metric_cli is not None:
        return None
    scorer = {"scorer": copy.deepcopy(job.scorer)}
    if payload_uses_token_source(scorer, TOKEN_SOURCE_BYOK, default_token_source=TOKEN_SOURCE_MANAGED):
        try:
            inject_byok_connections(scorer, username=username, vault=vault, default_token_source=TOKEN_SOURCE_MANAGED)
        except ValueError:
            return "hardening.byok_missing"
        except DomainError as error:
            # No vault key, or a saved key the vault cannot decrypt: either
            # way the user must save the key again, so it is missing.
            if error.code in {"billing.byok_not_configured", "billing.byok_key_undecryptable"}:
                return "hardening.byok_missing"
            return "hardening.byok_not_served"
    return None


def close_ended_hardening_holds(engine: Engine, *, limit: int = HOLD_SWEEP_LIMIT) -> int:
    """Close the budget holds that stayed open on ended jobs.

    A hold stays on an ended row when its close failed. Nothing claims an
    ended job again, so without this sweep the hold would never close.

    Args:
        engine: SQLAlchemy engine of the job store.
        limit: The most rows to close in one call.

    Returns:
        How many holds closed.
    """
    with Session(engine) as session:
        rows = session.execute(
            select(
                HardeningJobModel.id,
                HardeningJobModel.username,
                HardeningJobModel.job,
                HardeningJobModel.budget_operation_id,
            )
            .where(
                HardeningJobModel.status.not_in(WAITING_OR_QUEUED),
                HardeningJobModel.budget_operation_id.is_not(None),
            )
            .order_by(HardeningJobModel.updated_at)
            .limit(limit)
        ).all()
    service = BudgetService(engine=engine)
    closed = 0
    for job_id, username, document, operation_id in rows:
        if not finish_hardening_budget(service, HardeningJob.model_validate(document), username, operation_id):
            continue
        with Session(engine) as session:
            cleared = session.execute(
                update(HardeningJobModel)
                .where(HardeningJobModel.id == job_id, HardeningJobModel.budget_operation_id == operation_id)
                .values(budget_operation_id=None)
            )
            session.commit()
        closed += cleared.rowcount
    return closed


def _sweep_ended_holds(engine: Engine) -> None:
    """Run :func:`close_ended_hardening_holds` at most once each :data:`HOLD_SWEEP_SECONDS`.

    Args:
        engine: SQLAlchemy engine of the job store.
    """
    global _last_sweep
    with _sweep_lock:
        now = time.monotonic()
        if _last_sweep and now - _last_sweep < HOLD_SWEEP_SECONDS:
            return
        _last_sweep = now
    try:
        close_ended_hardening_holds(engine)
    except Exception:
        # The next sweep tries again; one bad sweep must not stop the worker loop.
        logger.exception("Could not close the open holds of ended hardening jobs.")


def _renew_until(
    engine: Engine,
    job_id: str,
    claim: str,
    lease_seconds: float,
    stop: threading.Event,
    lost: threading.Event,
    on_renew: Callable[[], None],
) -> None:
    """Renew the lease every third of its window until the pass ends or the claim is lost.

    Args:
        engine: SQLAlchemy engine of the job store.
        job_id: The job.
        claim: The claim token.
        lease_seconds: The lease window.
        stop: Set when the pass ends.
        lost: Set here when another claim took the job.
        on_renew: Called after each successful renewal.
    """
    while not stop.wait(lease_seconds / 3):
        try:
            if not renew_hardening_lease(engine, job_id, claim=claim, lease_seconds=lease_seconds):
                logger.warning("Hardening job %s: another claim took the lease.", job_id)
                lost.set()
                return
            on_renew()
        except Exception:
            # A missed renewal only shortens the lease.
            logger.exception("Hardening job %s: the lease renewal failed.", job_id)


def _ended(job: HardeningJob, error: str) -> HardeningJob:
    """End a job as failed, with the spend it already had.

    Args:
        job: The job.
        error: The error code.

    Returns:
        A changed copy of the job.
    """
    ended = job.model_copy(deep=True)
    ended.status = "failed"
    ended.error = error
    ended.reserved_usd = ended.spent_usd
    return ended


def _pin_commit(job: HardeningJob, commit: str | None) -> HardeningJob:
    """Pin later passes of a job to the commit its first pass staged.

    Args:
        job: The job after the pass.
        commit: The staged commit, if a pass reached its runner.

    Returns:
        The job; a copy with ``target.repo.commit`` set when it was unset.
    """
    repo = (job.target or {}).get("repo")
    if not commit or not isinstance(repo, dict) or repo.get("commit"):
        return job
    pinned = job.model_copy(deep=True)
    assert pinned.target is not None
    pinned.target["repo"]["commit"] = commit
    return pinned


def _tree_text(archive: Path) -> str:
    """Return the text files of a packed tree, cut at a size limit.

    Args:
        archive: The stripped tree.

    Returns:
        Each text file with its path, until the limit.
    """
    parts: list[str] = []
    size = 0
    with tarfile.open(archive) as tree:
        for member in tree:
            if not member.isreg():
                continue
            handle = tree.extractfile(member)
            if handle is None:
                continue
            raw = handle.read(MAX_FILE_CHARS + 1)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            block = f"--- {member.name}\n{text[:MAX_FILE_CHARS]}\n"
            if size + len(block) > MAX_TREE_CHARS:
                parts.append("--- (the rest of the tree is cut)\n")
                break
            parts.append(block)
            size += len(block)
    return "".join(parts)


def _tree_files(archive: Path) -> list[str]:
    """Return the file paths of a packed tree, for the lead agent.

    Args:
        archive: The stripped tree.

    Returns:
        The regular files' paths, at most :data:`MAX_LEAD_FILES`, then a
        "(cut)" line when the tree has more.
    """
    with tarfile.open(archive) as tree:
        files = [member.name for member in tree if member.isreg()]
    if len(files) <= MAX_LEAD_FILES:
        return files
    return [*files[:MAX_LEAD_FILES], f"(cut: {len(files) - MAX_LEAD_FILES} more files)"]


def _diff_only(reply: str) -> str:
    """Return the git diff in a reply, without a Markdown fence around it.

    Args:
        reply: The reply text.

    Returns:
        The diff from its first ``diff --git`` line; the stripped reply when there is none.
    """
    start = reply.find("diff --git")
    text = reply[start:] if start >= 0 else reply.strip()
    return text.split("\n```", 1)[0].rstrip() + "\n" if text else ""
