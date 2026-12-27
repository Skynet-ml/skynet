"""Step-by-step repository run setup for the remote MCP server (SKY-320).

An MCP client builds a repository run the way the run wizard does, one step
at a time: repository, data, scorer, contract, models, engine and budget. Each step
saves its part of a server-side draft and answers with feedback: what it
saved, the problems it found, and the next tool to call. ``repo_draft_review``
checks the whole draft and prices its smallest spending limit.
``repo_draft_preflight`` runs the paid setup check of ``/wizard/preflight``
under the run's own budget, so the submit reuses it. ``repo_draft_submit``
starts the run. Both need ``confirm=true`` and a ``max_cost_cents`` the user
agreed to (SKY-600). ``repo_judge_score`` scores the client's own versions
against the draft's contract under one budget (SKY-696).

The submission goes through the same path as ``POST /blackbox/run``
(:func:`core.api.routers.submissions.submit_repo_payload`), so the run gets
the same admission, balance check, protected budget and replay protection.
No step runs user code or spends money before the preflight or the submit.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import math
import traceback
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Lock, Thread
from typing import Annotated, Any, Literal

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..billing.budgets import CHUNK_CENTS, BudgetConflictError, BudgetError, BudgetService
from ..billing.operation_pricing import json_fingerprint
from ..billing.service import StripeBillingService
from ..config import settings
from ..connectors import github, repo_hosts
from ..connectors.github_repo import LoadedToken, NoToken, RepoFetchError, public_only_text
from ..connectors.transport import label
from ..connectors.vault import ConnectorVault
from ..exceptions import ServiceError
from ..local import git_access
from ..models.blackbox import (
    BLACKBOX_ENGINE_SHINKA_EVOLVE,
    BLACKBOX_ITERATION_LIMIT_ENGINES,
    BLACKBOX_MAX_EXTRA_REFLECTION_MODELS,
    DRAFT_FILE_BYTES,
    BlackboxBudget,
    BlackboxRepoSource,
    BlackboxRunRequest,
)
from ..models.common import PROVIDER_SORTS, ModelConfig, ProviderRouting, SplitFractions
from ..service_gateway.agents.workspace_tools import (
    ASCENT_TOML_EXAMPLE,
    METRIC_GUIDE,
    ascent_toml_diagnostics,
    diagnostic_text,
    model_diagnostics,
    omitted_text,
)
from ..service_gateway.optimization.blackbox.repo_constraints import (
    CONSTRAINTS_FILE,
    CONSTRAINTS_REQUIRED,
    ERROR,
    ConstraintsError,
    parse_constraints,
)
from ..service_gateway.optimization.blackbox.service import engine_catalog, validate_job
from ..storage.artifacts import make_storable
from ..storage.models import McpRunDraftModel
from .agent_engine import check_subscription_clis
from .auth import AuthenticatedUser
from .errors import DomainError
from .mcp_oauth import SCOPE_READ, SCOPE_WRITE
from .model_billing import normalize_model_token_sources, routes_through_openrouter
from .preflight_execution import WizardPreflightRequest
from .remote_mcp import _domain_tool_error, _request_locale, _user
from .repo_judge import (
    ENDED_DETAIL,
    MAX_PATCH_CHARS,
    JudgeError,
    JudgePendingError,
    is_opening,
    judge_call,
    judge_key,
    open_session,
    open_session_ids,
    session_minimum_cents,
)
from .routers.connectors import connector_secret
from .routers.execution_budgets import budget_http_error
from .routers.hardening import _load as _load_hardening_job
from .routers.models import box_hold_cents, call_hold_cents
from .routers.setup_billing import bills_setup_from_wallet
from .routers.submissions import (
    _BLACKBOX_WORKFLOW,
    _admit_byok_models,
    _enforce_balance,
    run_budget_uncapped,
    staged_repo_cases,
    submit_repo_payload,
)
from .routers.wizard_preflight import checked_preflight, localize_preflight
from .submission_idempotency import resolve_submission_replay_keys

STEPS = ("repository", "data", "scorer", "contract", "models", "engine", "budget")
_REQUIRED_STEPS = ("repository", "scorer", "contract", "models", "engine")
_STEP_TOOLS = {step: f"repo_draft_set_{step}" for step in STEPS}
_CASE_KEYS = frozenset({"input", "expected"})
# A draft is a scratch setup, not a saved object; old ones go so a client
# that never submits cannot grow the table without limit.
_MAX_DRAFTS_PER_ACCOUNT = 20
_DRAFT_MAX_AGE = timedelta(days=7)
# Matches the wizard: a model call reserves at least one dollar, and the
# default limit is at least five dollars.
_MIN_CALL_HOLD_CENTS = 100
_MIN_SUGGESTED_LIMIT_CENTS = 500
# The run takes its budget in leases, so a limit below one lease is refused. The account's setup
# billing setting decides whether the setup check bills the balance or this limit (SKY-923, SKY-925).
_LIMIT_DESCRIPTION = (
    "Spending limit of this run, in cents. The account's setup billing setting decides whether the setup "
    f"check bills the balance or this limit. Outside local mode, the limit must be at least {CHUNK_CENTS} cents, "
    "and more when the setup check bills this limit. Use min_max_cost_cents and suggested_max_cost_cents from "
    "repo_draft_review."
)
_PENDING_RETRY_SECONDS = 5
# A score can take minutes, longer than an MCP client waits for one tool call, so the tool answers
# in_progress at this bound while the score continues in the background.
_JUDGE_ANSWER_SECONDS = 25
# A deploy stops the task with SIGTERM, and ECS kills it 120 s later
# (infra/terraform/modules/environment/services.tf, stop_timeout). The
# shutdown waits this long for background scores, so they can store their
# outcome before the kill.
_DRAIN_SECONDS = 100
_TREE_SAMPLE = 60
_SCORER_NAMES = ("score", "metric")

logger = logging.getLogger(__name__)

# The background judge scores that still run, so the app shutdown can wait for them.
_IN_FLIGHT: set[Future[dict[str, Any]]] = set()
_IN_FLIGHT_LOCK = Lock()
# The running score of each call key, so a poll waits on it and starts no second
# background thread. It is per process: a poll on another worker starts its own
# thread, and the judge's stored claim keeps that from scoring twice.
_RUNNING: dict[tuple[Any, ...], Future[dict[str, Any]]] = {}

TokenSource = Literal["managed", "byok"]
StepCheck = Callable[[dict[str, Any], str], tuple[list[str], list[str], dict[str, Any]]]


def _refuse_lower_limit(job_store: Any, username: str, budget_key: str, max_cost_cents: int) -> None:
    """Refuse a retry that asks for less than the budget its key already made.

    The submission reuses the budget a known key made, so the run would keep
    the higher limit without a word. A retry that asks for more is allowed:
    the submission lowers a first limit to what the balance can back. A retry
    with the first limit is allowed too, also after the user raised the
    total in the app: ``BudgetService.create`` returns the existing budget
    unchanged when ``max_cost_cents`` equals its creation total. Known limit:
    the budget stores only a hash of the creation total. If the balance cap
    lowered the first limit and the user then raised the total, the original
    request gets this refusal, which names the run.

    Args:
        job_store: Store whose engine holds the budgets.
        username: Account that asks.
        budget_key: Budget creation key of the agent's idempotency key.
        max_cost_cents: Spending limit of this call.

    Raises:
        ToolError: When the key's budget total is above ``max_cost_cents``.
    """
    engine = getattr(job_store, "engine", None)
    if engine is None:
        return
    service = BudgetService(engine=engine)
    try:
        existing = service.find_by_creation_key(username, budget_key)
        if existing is None or max_cost_cents >= existing.total_cents:
            return
        service.create(
            username, max_cost_cents, idempotency_key=budget_key, uncapped=run_budget_uncapped(max_cost_cents)
        )
    except BudgetConflictError as error:
        detail = f"This idempotency_key already has a limit of {existing.total_cents} cents. "
        payload: dict[str, Any] = {"code": "budget.conflict", "status": 409}
        if existing.job_id:
            payload["optimization_id"] = existing.job_id
            detail += "Use get_run or stop_run on optimization_id, or a new key for a run with a lower limit."
        else:
            detail += "Use a new key for a run with a lower limit."
        payload["detail"] = detail
        raise ToolError(json.dumps(payload)) from error
    except BudgetError:
        # The submission reads the same wallet next and reports this with its own code.
        return


def _now() -> datetime:
    """Return the current time in UTC."""
    return datetime.now(UTC)


def _load_draft(session: Session, draft_id: str, username: str, *, lock: bool = False) -> McpRunDraftModel:
    """Load one of the account's drafts that is not expired.

    Args:
        session: Open database session.
        draft_id: The draft.
        username: Account that owns it.
        lock: Lock the row until the session commits, for a read-modify-write.

    Returns:
        The draft row.

    Raises:
        ToolError: When the account has no draft with this id, or the draft expired.
    """
    row = session.get(McpRunDraftModel, draft_id, with_for_update=lock)
    if row is None or row.username != username:
        raise ToolError("Unknown draft_id. Call repo_draft_start for a new draft.")
    # SQLite gives back naive datetimes; the column stores UTC.
    updated = row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=UTC)
    if updated < _now() - _DRAFT_MAX_AGE:
        raise ToolError("This draft expired after 7 days without changes. Call repo_draft_start for a new draft.")
    return row


def _remaining(spec: dict[str, Any]) -> list[str]:
    """List the required steps the draft does not have yet.

    The contract step is required until the repository step finds an
    ``ascent.toml`` in the repository, so a draft with no repository step
    needs it. ``None`` means unknown: the tree was too large to list whole, or
    the draft is older than the field. Then the step is not required here, and
    the review reads the tree for the file.

    Args:
        spec: The whole draft.

    Returns:
        The missing required steps, in step order.
    """
    repo_file = spec["repository"].get("has_ascent_toml") if spec.get("repository") else False
    return [
        step for step in _REQUIRED_STEPS if step not in spec and not (step == "contract" and repo_file is not False)
    ]


def _feedback(
    draft_id: str, spec: dict[str, Any], step: str | None, issues: list[str], notes: list[str], **extra: Any
) -> dict[str, Any]:
    """Build the answer every step gives: what it saved and what comes next.

    Args:
        draft_id: The draft.
        spec: The whole draft after this step.
        step: The step that ran, if any.
        issues: Problems that block the run until fixed.
        notes: Facts the agent should know or tell the user.
        **extra: More fields for this step's answer.

    Returns:
        The step's feedback.
    """
    remaining = _remaining(spec)
    if issues and step is not None:
        next_tool = _STEP_TOOLS[step]
    elif remaining:
        next_tool = _STEP_TOOLS[remaining[0]]
    else:
        next_tool = "repo_draft_review"
    return {
        "draft_id": draft_id,
        "step": step,
        "saved": spec.get(step) if step else None,
        "issues": issues,
        "notes": notes,
        "remaining_steps": remaining,
        "next_tool": next_tool,
        **extra,
    }


def _github_token(job_store: Any, username: str, provider: str = github.PROVIDER) -> LoadedToken:
    """Return the account's token for a repository host, or why there is none.

    Args:
        job_store: Store whose engine holds the connector vault.
        username: The account.
        provider: The repository host.

    Returns:
        The access token, or the reason for an anonymous read of a public repository.
    """
    try:
        return LoadedToken(connector_secret(ConnectorVault(job_store.engine), username, provider).access_token)
    except DomainError as error:
        return LoadedToken(None, error)


def repository_issues(
    job_store: Any, username: str, repo: dict[str, Any]
) -> tuple[list[str], list[str], list[str], bool | None]:
    """Check that the repository, its ref and its editable paths exist on the repository host.

    Args:
        job_store: Store whose engine holds the connector vault.
        username: The account.
        repo: The draft's repository part.

    Returns:
        The issues, the notes, a sample of the repository's top-level paths, and
        whether the repository has an ``ascent.toml`` (``None`` when unknown).
    """
    provider = repo_hosts.provider_of(repo)
    host = label(provider)
    ref = repo.get("commit") or repo.get("branch") or ""
    where = f" at '{ref}'" if ref else ""
    notes: list[str] = []
    mac_git = git_access.method_for(provider)
    if mac_git is not None:
        # The Mac app reads with the Mac's own git access, never a Skynet token (SKY-1249).
        try:
            tree = git_access.tree_entries(mac_git, repo["repository"], ref)
        except RepoFetchError as error:
            return [f"Cannot read {repo['repository']}{where} on {host}: {error}"], notes, [], None
    else:
        if provider == github.PROVIDER:
            loaded = _github_token(job_store, username)
        else:
            loaded = _github_token(job_store, username, provider)
        token, no_token = loaded.token, loaded.no_token
        if no_token is NoToken.ABSENT and not settings.local_mode:
            notes.append(f"{host} is not connected to this account, so only a public repository can be read.")
        elif no_token is not None and not settings.local_mode:
            notes.append(public_only_text(host, no_token))
        try:
            if provider == github.PROVIDER:
                tree = github.tree_entries(token, repo["repository"], ref)
            else:
                tree = repo_hosts.host(provider).tree_entries(token, repo["repository"], ref)
        except DomainError as error:
            issue = f"Cannot read {repo['repository']}{where} on {host} ({error.code})."
            if settings.local_mode:
                issue += f" {repo_hosts.mac_advice(provider)}"
            elif no_token is not None:
                advice = {
                    NoToken.ABSENT: f"connect {host} in Skynet first",
                    NoToken.EXPIRED: f"reconnect {host} in Skynet first",
                    NoToken.UNAVAILABLE: "try again later",
                }[no_token]
                issue += f" For a private repository, {advice}."
            return [issue], notes, [], None
    paths = {entry["path"] for entry in tree["entries"]}
    has_contract = True if CONSTRAINTS_FILE in paths else (None if tree["truncated"] else False)
    top_level = sorted({path.split("/", 1)[0] for path in paths})[:_TREE_SAMPLE]
    missing = [path for path in repo["editable_paths"] if path != "." and path not in paths]
    if missing and tree["truncated"]:
        notes.append("The repository is too large to list whole, so the editable paths were not all checked.")
        missing = []
    issues = [f"Editable path '{path}' does not exist in the repository." for path in missing]
    return issues, notes, top_level, has_contract


def case_shape_issues(cases: list[dict[str, Any]]) -> list[str]:
    """Check that each inline case has the shape staged cases get from ``rows_to_cases`` (E42).

    Args:
        cases: The inline cases of the data step.

    Returns:
        One issue that names the first bad case and the count, or no issue.
    """
    bad = [number for number, case in enumerate(cases, start=1) if "input" not in case or set(case) - _CASE_KEYS]
    if not bad:
        return []
    keys = ", ".join(sorted(cases[bad[0] - 1])) or "no keys"
    return [
        f'Each inline case must be {{"input": ..., "expected": ...}}; "expected" is optional. '
        f"Case {bad[0]} has {keys}, and {len(bad)} of {len(cases)} cases have another shape."
    ]


def draft_metric_entry(spec: dict[str, Any]) -> str | tuple[str, ...] | None:
    """Read the ``[metric] entry`` of the draft's own ``ascent.toml``.

    Args:
        spec: The whole draft.

    Returns:
        The entry, or ``None`` when the draft has no valid contract, as the
        repository's own file is not read here.
    """
    text = (spec.get("contract") or {}).get("ascent_toml")
    if not text:
        return None
    try:
        return parse_constraints(str(text).encode("utf-8", "surrogatepass")).metric.entry
    except ConstraintsError:
        return None


def draft_scorer_issues(metric_code: str, spec: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Check the scorer step against the draft's ``[metric] entry`` (SKY-738).

    A command entry needs no metric code. Without the draft's own contract, the
    run's staging checks the repository's entry.

    Args:
        metric_code: The scorer source; empty for a command metric.
        spec: The whole draft.

    Returns:
        The issues and the notes.
    """
    entry = draft_metric_entry(spec)
    if isinstance(entry, tuple):
        note = "The metric box runs the [metric] entry command, so it does not use the metric code."
        return [], [note] if metric_code.strip() else []
    if metric_code.strip():
        function = entry.rsplit(":", 1)[1] if entry else None
        return scorer_issues(metric_code, bool(spec.get("data")), function=function, entry_known=entry is not None)
    if entry is not None:
        return [
            f"The [metric] entry {entry} names a Python function, so the scorer needs metric code."
            " Set it with repo_draft_set_scorer, or make the entry a command."
        ], []
    return [], [
        f"The scorer has no metric code, so the repository's {CONSTRAINTS_FILE} must give [metric] entry as a"
        " command. The run's setup checks it."
    ]


def scorer_issues(
    metric_code: str, has_cases: bool, *, function: str | None = None, entry_known: bool = True
) -> tuple[list[str], list[str]]:
    """Check scorer code statically: it parses and defines the scorer function.

    The code never runs here. The run's setup check runs it in the sandbox.

    Args:
        metric_code: The scorer source.
        has_cases: Whether the draft has data, so the scorer can get a case.
        function: The function that ``[metric] entry`` names. ``None`` and
            ``score``, the default entry's function, keep the default lookup.
        entry_known: ``False`` when the draft has no ``ascent.toml`` of its
            own. The repository's file can then name another function, so a
            missing default function is a note, not an issue.

    Returns:
        The issues and the notes.
    """
    try:
        tree = ast.parse(metric_code)
    except SyntaxError as error:
        return [f"The scorer has a syntax error on line {error.lineno}: {error.msg}."], []
    except (ValueError, MemoryError, RecursionError):
        # Very deep nesting makes the parser give up without a SyntaxError.
        return ["Skynet cannot parse the scorer. Make it simpler."], []
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
    names = _SCORER_NAMES if function in (None, "score") else (function,)
    bound, named = _scorer_binding(tree, names)
    if bound and named is None:
        # The runner takes any callable bound to the name, such as an import,
        # an instance or a decorated function, so only the run's setup check
        # can check it.
        return [], ["Skynet cannot check an imported, assigned or decorated scorer before the run's setup check."]
    if names != _SCORER_NAMES and not bound:
        # Like the runner, a named entry function has no fallback to the single function.
        return [f"The scorer must define {function}(...), the function that [metric] entry names."], []
    scorer = named or (functions[0] if len(functions) == 1 else None)
    if scorer is None and not entry_known:
        return [], [
            "The scorer defines no score(...) or metric(...). The run's setup checks the function that the"
            f" repository's {CONSTRAINTS_FILE} [metric] entry names."
        ]
    if scorer is None:
        return [
            "The scorer must define score(repo_path), score(repo_path, case) or score(repo_path, case, output=None)."
        ], []
    args = scorer.args
    positional = len(args.posonlyargs) + len(args.args)
    if args.vararg is None and positional < 1:
        return [f"The scorer function {scorer.name} takes no arguments. Use score(repo_path)."], []
    # The runner calls the scorer with at most (repo_path, case, output) and
    # without await, so a coroutine or a generator result stops the run. The
    # output is what the [run] entry returned for the case (E39). The runner
    # calls fn(repo_path, case) today and passes no output when the file has no
    # [run] entry, so output must default to None.
    if isinstance(scorer, ast.AsyncFunctionDef):
        return [f"The scorer function {scorer.name} is async. Use a plain def."], []
    if any(isinstance(node, ast.Yield | ast.YieldFrom) for node in _own_nodes(scorer)):
        return [f"The scorer function {scorer.name} uses yield. Return the score instead."], []
    required = positional - len(args.defaults)
    if required > 3 or any(default is None for default in args.kw_defaults):
        return [f"The scorer function {scorer.name} needs more arguments than (repo_path, case, output)."], []
    if required == 3:
        return [
            f"The scorer function {scorer.name} needs output. Write score(repo_path, case, output=None), because"
            " a run with no [run] entry passes no output."
        ], []
    issues: list[str] = []
    notes: list[str] = []
    if _returns_bare_number(scorer):
        issues.append(
            f"The scorer function {scorer.name} returns a bare number. Return an object with score: "
            "{'score': ..., 'feedback': ...}. The feedback is optional."
        )
    if _returns_pair(scorer):
        issues.append(
            f"The scorer function {scorer.name} returns a pair. Return an object with score: "
            "{'score': ..., 'feedback': ...}. The feedback is optional."
        )
    if _gives_no_feedback(scorer):
        notes.append(
            f"The scorer function {scorer.name} returns no feedback, so the proposer sees only the scores. "
            "Add 'feedback' to say what was wrong or missing."
        )
    if has_cases and args.vararg is None and positional < 2:
        # The runner calls a one-argument scorer without the case, so this runs.
        notes.append(f"The scorer function {scorer.name} does not take the case, so every case gets the same score.")
    return issues, notes


def _scorer_binding(
    tree: ast.Module, candidates: tuple[str, ...]
) -> tuple[bool, ast.FunctionDef | ast.AsyncFunctionDef | None]:
    """Find the top-level binding the runner uses as the scorer.

    Like the runner, an earlier name in ``candidates`` wins, and the last top-level
    binding of the name wins.

    Args:
        tree: The parsed scorer module.
        candidates: The scorer names to look for, in order.

    Returns:
        Whether a scorer name is bound, and the function when that binding is
        a plain ``def`` without decorators.
    """
    for name in candidates:
        bound = False
        function: ast.FunctionDef | ast.AsyncFunctionDef | None = None
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                names = [node.name]
            elif isinstance(node, ast.Import | ast.ImportFrom):
                names = [alias.asname or alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.Assign):
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.AnnAssign | ast.AugAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            else:
                continue
            if name in names:
                bound = True
                plain = isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not node.decorator_list
                function = node if plain else None
        if bound:
            return True, function
    return False, None


def _returns_bare_number(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Tell whether ``function`` has a ``return`` of a number literal.

    A bare number is not a metric answer, also on an error path, so this
    catches the mistake before the paid run. Nested functions are not checked.

    Args:
        function: The scorer function node.

    Returns:
        True when one of its own ``return`` statements gives a number literal.
    """
    for node in _own_nodes(function):
        if isinstance(node, ast.Return):
            value = node.value
            if isinstance(value, ast.UnaryOp):
                value = value.operand
            # The runner refuses bools too: they are ints.
            if isinstance(value, ast.Constant) and isinstance(value.value, int | float):
                return True
    return False


def _returns_pair(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Tell whether ``function`` has a ``return`` of a two-item tuple literal.

    A pair is not a metric answer (SKY-769). Nested functions are not checked.

    Args:
        function: The scorer function node.

    Returns:
        True when one of its own ``return`` statements gives a two-item tuple.
    """
    return any(
        isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2
        for node in _own_nodes(function)
    )


def _gives_no_feedback(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Tell whether every ``return`` of ``function`` is a dict literal with no ``feedback`` key.

    Any other return value, a ``**`` unpacking, or a key that is not a literal
    can hold feedback, so it gives no note. Nested functions are not checked.

    Args:
        function: The scorer function node.

    Returns:
        True when the function returns only dict literals and none names ``feedback``.
    """
    values = [node.value for node in _own_nodes(function) if isinstance(node, ast.Return)]
    if not values or not all(
        isinstance(value, ast.Dict) and all(isinstance(key, ast.Constant) for key in value.keys) for value in values
    ):
        return False
    return not any(key.value == "feedback" for value in values for key in value.keys)


def _own_nodes(function: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Yield the nodes of ``function``'s body, without nested functions or classes.

    Args:
        function: The scorer function node.

    Yields:
        Each node that runs as part of ``function`` itself.
    """
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _model_entries(models: dict[str, Any]) -> list[tuple[str, str]]:
    """List the ``(name, token_source)`` of every model of the draft's models part.

    Args:
        models: The draft's models part.

    Returns:
        One entry for each model.
    """
    names = [models["reflection_model"], *models.get("extra_models", [])]
    if models.get("scorer_model"):
        names.append(models["scorer_model"])
    return [(name, models["token_source"]) for name in names]


def _model_config(entry: tuple[str, str], models: dict[str, Any]) -> dict[str, Any]:
    """Build the request model config of one ``_model_entries`` entry.

    Args:
        entry: The model's name and token source.
        models: The draft's models part, read for the model's provider routing.

    Returns:
        The model config of the run request.
    """
    name, source = entry
    routing = (models.get("provider_routing") or {}).get(name)
    return {
        "name": name,
        "token_source": source,
        **({"provider_routing": routing} if routing else {}),
    }


def parse_provider_routing(raw: dict[str, dict[str, Any]], names: list[str]) -> dict[str, dict[str, Any]]:
    """Validate the provider routing of each named model of the models step (SKY-961).

    Args:
        raw: Routing objects keyed by model name.
        names: The model names the step sets.

    Returns:
        Each model's routing with only the fields that differ from the defaults.

    Raises:
        ToolError: When a key names no model of the step, or a routing object
            is not valid. The message lists the valid ``sort`` values.
    """
    parsed: dict[str, dict[str, Any]] = {}
    for name, value in raw.items():
        key = name.strip()
        if key not in names:
            raise ToolError(f"provider_routing names '{key}', which is not a model of this step.")
        try:
            routing = ProviderRouting.model_validate(value)
        except ValidationError as error:
            raise ToolError(
                f"provider_routing for '{key}' is not valid: {'; '.join(_validation_issues(error))}."
                f" Fields: order, only, ignore, allow_fallbacks, sort. sort is one of: {', '.join(PROVIDER_SORTS)}."
            ) from error
        fields = routing.model_dump(exclude_defaults=True)
        # A defaults-only object routes nothing, so it is not stored as a routing.
        if fields:
            parsed[key] = fields
    return parsed


def routing_issues(models: dict[str, Any]) -> list[str]:
    """Report each model whose provider routing cannot reach OpenRouter, as submit would refuse it.

    Args:
        models: The draft's models part.

    Returns:
        One issue for each routed model on a non-OpenRouter key.
    """
    return [
        f"provider_routing applies only to managed models or an OpenRouter key. Remove it from '{entry[0]}'."
        for entry in _model_entries(models)
        if (config := _model_config(entry, models)).get("provider_routing") and not _reaches_openrouter(config)
    ]


def _reaches_openrouter(config: dict[str, Any]) -> bool:
    """Report whether one model config's calls go to OpenRouter, without raising.

    The step and review checks call this on a saved draft, so an exception
    here would break every later review and submit of that draft.

    Args:
        config: A ``_model_config`` result.

    Returns:
        False for a config that does not validate.
    """
    try:
        return routes_through_openrouter(ModelConfig.model_validate(config))
    except ValidationError:
        return False


def model_issues(models: dict[str, Any], http_client: Callable[[], httpx.Client]) -> tuple[list[str], list[str]]:
    """Check that this server can run the token source, and that managed models have a verified price.

    The source rules mirror ``enforce_local_mode_sources``, so a draft that
    review calls ready is not refused at submit for its token source.

    Args:
        models: The draft's models part.
        http_client: Factory for the model catalog client.

    Returns:
        The issues and the notes.
    """
    entries = _model_entries(models)
    sources = {source for _, source in entries}
    # A draft saved before SKY-1208 can still name the removed CLI subscription source.
    if sources - {"managed", "byok"}:
        return ["CLI subscription models are no longer supported. Use token_source 'managed' or 'byok'."], []
    if settings.local_mode and "managed" in sources:
        return ["The desktop app cannot use managed models. Use token_source 'byok'."], []
    if "managed" not in sources:
        return [], ["Skynet cannot check a model on your own key before the run starts."]
    issues: list[str] = []
    with http_client() as client:
        for name, source in entries:
            if call_hold_cents(name, source, client=client) is None:
                issues.append(f"Skynet has no verified price for model '{name}'. Choose another model.")
    return issues, []


def engine_issues(spec: dict[str, Any]) -> list[str]:
    """Check the engine against the repository catalog and the other steps.

    Args:
        spec: The whole draft.

    Returns:
        The issues.
    """
    engine = spec["engine"]["engine"]
    catalog = {entry.id: entry for entry in engine_catalog("en").engines}
    entry = catalog.get(engine)
    if entry is None:
        return [f"Unknown engine '{engine}'. Use one of: {', '.join(sorted(catalog))}."]
    issues: list[str] = []
    if not entry.available:
        issues.append(f"Engine '{engine}' cannot run a repository here: {entry.unavailable_reason}")
    if spec.get("models", {}).get("extra_models") and engine != BLACKBOX_ENGINE_SHINKA_EVOLVE:
        issues.append(f"Extra optimization models apply only to {BLACKBOX_ENGINE_SHINKA_EVOLVE}. Remove them.")
    if spec.get("budget", {}).get("max_iterations") is not None and engine not in BLACKBOX_ITERATION_LIMIT_ENGINES:
        issues.append("An iteration limit applies only to ShinkaEvolve.")
    return issues


def engine_choices() -> list[dict[str, Any]]:
    """List the repository engines with their availability, for the agent to offer."""
    return [
        {"id": entry.id, "label": entry.label, "description": entry.description, "available": entry.available}
        for entry in engine_catalog("en").engines
    ]


def build_request(spec: dict[str, Any]) -> BlackboxRunRequest:
    """Build the repository run request from a complete draft.

    Args:
        spec: The whole draft.

    Returns:
        The run request, without a spending limit.

    Raises:
        ValidationError: When the parts do not form a valid request.
    """
    data = spec.get("data") or {}
    models = spec["models"]
    scorer = spec["scorer"]
    # A draft stored before SKY-746 keeps its text under the old key; it reads as no draft contract.
    contract = (spec.get("contract") or {}).get("ascent_toml")
    entries = _model_entries(models)
    extra_count = len(models.get("extra_models", []))
    body: dict[str, Any] = {
        "name": spec.get("name"),
        "description": spec.get("description"),
        "objective": spec.get("objective"),
        "recipe": "repo",
        "scorer": {
            "kind": "python",
            "metric_code": scorer.get("metric_code") or None,
            # No code means a command [metric] entry; staging refuses a Python entry without code (SKY-738).
            "command_metric": not (scorer.get("metric_code") or "").strip(),
            "timeout_seconds": scorer["timeout_seconds"],
            **({"model": _model_config(entries[-1], models)} if models.get("scorer_model") else {}),
        },
        "cases": data.get("cases"),
        "staged_dataset_id": data.get("staged_dataset_id"),
        "input_fields": data.get("input_fields") or [],
        "expected_field": data.get("expected_field"),
        # A draft without a split, or from before SKY-1196, keeps the 70/15/15 default.
        "split": data.get("split"),
        "budget": spec.get("budget") or {},
        "strategy": {"mode": "single", "engine": spec["engine"]["engine"]},
        "target": {
            "kind": "repo",
            "setup_command": spec["repository"].get("setup_command"),
            "repo": {
                **{key: spec["repository"].get(key) for key in ("repository", "branch", "commit", "editable_paths")},
                **repo_hosts.git_kwargs(repo_hosts.provider_of(spec["repository"])),
                # The contract travels like the setup screen's draft; a pinned
                # commit is the tree the agent wrote it for, a branch has none.
                **(
                    {
                        "draft_files": {CONSTRAINTS_FILE: contract},
                        "draft_base": spec["repository"].get("commit"),
                        "contract_source": "mcp",
                    }
                    if contract
                    else {}
                ),
            },
        },
        "task_model_config": None,
        "reflection_model_config": _model_config(entries[0], models),
        "extra_reflection_model_configs": [_model_config(entry, models) for entry in entries[1 : 1 + extra_count]],
        "token_source": models["token_source"],
    }
    return BlackboxRunRequest.model_validate(body)


def _validation_issues(error: ValidationError) -> list[str]:
    """Turn a request validation error into short issue lines."""
    return [str(item.get("msg", "")).removeprefix("Value error, ") for item in error.errors()]


def repo_floor_cents(spec: dict[str, Any], http_client: Callable[[], httpx.Client]) -> tuple[int, list[str]]:
    """Estimate the smallest spending limit a repository draft can start with.

    It mirrors the wizard and ``check_run``: the boxes' hold plus one call of
    the dearest model.

    Args:
        spec: The whole draft.
        http_client: Factory for the model catalog client.

    Returns:
        The floor in cents, and the models the catalog has no price for.
    """
    entries = _model_entries(spec["models"])
    boxes = math.ceil(box_hold_cents())
    unpriced: list[str] = []
    holds: list[Decimal] = []
    with http_client() as client:
        for name, source in entries:
            hold = call_hold_cents(name, source, client=client)
            if hold is None:
                unpriced.append(name)
            else:
                holds.append(hold)
    return boxes + max(_MIN_CALL_HOLD_CENTS, math.ceil(max(holds, default=Decimal(0)))), unpriced


def _missing_step_issue(step: str) -> str:
    """Say which step is missing and which tool sets it.

    Args:
        step: The missing step.

    Returns:
        The issue line; the contract issue says that a run needs the file.
    """
    if step == "contract":
        return (
            f"The draft and the repository have no {CONSTRAINTS_FILE}, and every run needs one. "
            f"Call repo_draft_contract_guide, then {_STEP_TOOLS[step]}."
        )
    return f"Step '{step}' is not done. Call {_STEP_TOOLS[step]}."


def contract_issues(text: str) -> tuple[list[str], list[str]]:
    """Parse the contract step's ``ascent.toml`` the way a run reads it.

    Args:
        text: The file text.

    Returns:
        Each error of the parser as an issue, which blocks the run, and the
        notes: each warning, which does not (SKY-763). Both lists hold at most
        20 diagnostics together, errors first; one last line counts the rest.
    """
    capped = model_diagnostics(*ascent_toml_diagnostics(text))
    issues = [diagnostic_text(item) for item in capped["diagnostics"] if item["level"] == ERROR]
    notes = [diagnostic_text(item) for item in capped["diagnostics"] if item["level"] != ERROR]
    if omitted := capped.get("diagnostics_omitted"):
        (issues or notes).append(omitted_text(omitted))
    if issues:
        return issues, notes
    return [], [
        *notes,
        f"The run writes this {CONSTRAINTS_FILE} over the repository's own; the repository stays unchanged.",
    ]


def review_draft(
    spec: dict[str, Any],
    user: AuthenticatedUser,
    *,
    job_store: Any,
    http_client: Callable[[], httpx.Client],
    judge_session: bool = False,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Check a whole draft again, and price it when it is complete.

    Args:
        spec: The whole draft.
        user: Account that owns it.
        job_store: Store that holds staged data, connectors and the wallet.
        http_client: Factory for the model catalog client.
        judge_session: True to price a judge session instead of a run.

    Returns:
        The issues, the notes, and the price fields (empty while steps are missing).
    """
    missing = _remaining(spec)
    if missing:
        return [_missing_step_issue(step) for step in missing], [], {}
    repo_problems, repo_notes, _top, has_contract = repository_issues(job_store, user.username, spec["repository"])
    issues, notes = list(repo_problems), list(repo_notes)
    if contract := (spec.get("contract") or {}).get("ascent_toml"):
        # As in repo_draft_set_contract: errors block the run, warnings are notes (SKY-763).
        contract_problems, contract_notes = contract_issues(contract)
        issues += contract_problems
        notes += contract_notes
    elif has_contract is False:
        issues.append(_missing_step_issue("contract"))
    data = spec.get("data") or {}
    issues += case_shape_issues(data.get("cases") or [])
    if data.get("staged_dataset_id"):
        try:
            rows = staged_repo_cases(
                data["staged_dataset_id"],
                input_fields=data.get("input_fields") or [],
                expected_field=data.get("expected_field"),
                job_store=job_store,
                username=user.username,
            )
            notes.append(f"The staged dataset has {len(rows)} cases.")
        except DomainError as error:
            issues.append(f"The staged dataset cannot be read ({error.code}). Stage it again and set the data step.")
    scorer_found, scorer_notes = draft_scorer_issues(spec["scorer"].get("metric_code") or "", spec)
    issues += scorer_found
    notes += scorer_notes
    issues += model_issues(spec["models"], http_client)[0]
    issues += routing_issues(spec["models"])
    issues += engine_issues(spec)
    try:
        request = build_request(spec)
    except ValidationError as error:
        return issues + _validation_issues(error), notes, {}
    floor, unpriced = repo_floor_cents(spec, http_client)
    request.max_cost_cents = max(floor, 1)
    try:
        validate_job(request)
    except ServiceError as error:
        issues.append(str(error))
    # A capped run takes its budget in leases, so the limit needs at least one lease. A setup check
    # that bills the balance takes none of the limit; one that bills the limit spends up to the floor
    # and must keep one lease for the run, as submit requires (SKY-925). A local BYOK run with a limit
    # takes leases too, so submit asks it for one lease. A judge session charges each scored call
    # directly and takes no lease (SKY-923).
    if judge_session:
        minimum = floor
    elif settings.local_mode or bills_setup_from_wallet(job_store.engine, user.username):
        minimum = max(floor, CHUNK_CENTS)
    else:
        minimum = floor + CHUNK_CENTS
    price = {
        "min_max_cost_cents": minimum,
        "suggested_max_cost_cents": max(_MIN_SUGGESTED_LIMIT_CENTS, minimum),
        "unpriced_models": unpriced,
        "spendable_cents": StripeBillingService(engine=job_store.engine).spendable_cents(user.username),
    }
    return issues, notes, price


def _ready_request(
    spec: dict[str, Any],
    draft_id: str,
    max_cost_cents: int,
    hardening_job_id: str | None,
    idempotency_key: str | None,
    user: AuthenticatedUser,
    *,
    job_store: Any,
    http_client: Callable[[], httpx.Client],
    session_minimum: Callable[[int], int] | None = None,
) -> tuple[BlackboxRunRequest, str, str | None]:
    """Check a whole draft and its limit, and build the run request and its keys.

    Without a key, the key is the draft id plus a fingerprint of the draft,
    the limit and the hardening job, so the preflight and the submit of one
    draft share it when they send the same arguments.

    Args:
        spec: The whole draft.
        draft_id: The draft.
        max_cost_cents: Spending limit the user agreed to.
        hardening_job_id: Optional metric-hardening job whose exploit suite the run ships.
        idempotency_key: Optional key from the client.
        user: Account that asks.
        job_store: Store that holds the draft's data, the hardening jobs and the wallet.
        http_client: Factory for the model catalog client.
        session_minimum: For a judge session, the rule that turns the run's floor into the session's minimum.

    Returns:
        The run request, the submission key, and the budget creation key.

    Raises:
        ToolError: When the draft has issues, the limit is below its floor,
            or the key already made a higher limit.
        DomainError: 404 when the account has no such hardening job.
    """
    issues, _notes, price = review_draft(
        spec, user, job_store=job_store, http_client=http_client, judge_session=session_minimum is not None
    )
    if issues:
        raise ToolError(json.dumps({"code": "draft.not_ready", "issues": issues, "next_tool": "repo_draft_review"}))
    floor = price["min_max_cost_cents"]
    minimum = floor if session_minimum is None else session_minimum(floor)
    if max_cost_cents < minimum:
        detail = (
            f"max_cost_cents {max_cost_cents} is below this run's minimum of {floor} cents."
            if session_minimum is None
            else f"A judge session needs max_cost_cents of at least {minimum} cents: "
            "one scored call and the final score."
        )
        raise ToolError(json.dumps({"code": "budget.below_minimum", "detail": detail, "min_max_cost_cents": minimum}))
    if hardening_job_id is not None:
        with Session(job_store.engine) as session:
            _load_hardening_job(session, user.username, hardening_job_id, lock=False)
    request = build_request(spec)
    request.max_cost_cents = max_cost_cents
    request.hardening_job_id = hardening_job_id
    # The limit and the hardening job are in the key: a changed limit gets its own
    # budget instead of the old one, and a changed job starts its own run.
    fingerprint = json_fingerprint(
        {"spec": spec, "max_cost_cents": max_cost_cents, "hardening_job_id": hardening_job_id}
    )
    key = idempotency_key or f"mcp-draft-{draft_id}-{fingerprint[:16]}"
    replay_keys = resolve_submission_replay_keys(
        request, username=user.username, workflow=_BLACKBOX_WORKFLOW, supplied_key=key
    )
    if replay_keys.budget is not None:
        _refuse_lower_limit(job_store, user.username, replay_keys.budget, max_cost_cents)
    return request, key, replay_keys.budget


def preflight_draft(
    spec: dict[str, Any],
    draft_id: str,
    max_cost_cents: int,
    hardening_job_id: str | None,
    idempotency_key: str | None,
    user: AuthenticatedUser,
    *,
    job_store: Any,
    http_client: Callable[[], httpx.Client],
    locale: str,
) -> dict[str, Any]:
    """Run the draft's paid setup check under the budget its submit uses.

    The budget comes from the same creation key as ``submit_draft``, and the
    check is the one ``/wizard/preflight`` runs. A submit with the same
    arguments finds that budget and the stored evidence, so it does not pay
    for the check again.

    Args:
        spec: The whole draft.
        draft_id: The draft.
        max_cost_cents: Spending limit the user agreed to.
        hardening_job_id: Optional metric-hardening job whose exploit suite the run ships.
        idempotency_key: Optional key; send the same one to the submit.
        user: Account that pays for the check.
        job_store: Store that holds the budget and the evidence.
        http_client: Factory for the model catalog client.
        locale: Locale tag for the check messages.

    Returns:
        The setup check result and the next tool.

    Raises:
        DomainError: 400 when a BYOK-only account picks a managed model, before any balance check or budget.
    """
    request, _key, budget_key = _ready_request(
        spec,
        draft_id,
        max_cost_cents,
        hardening_job_id,
        idempotency_key,
        user,
        job_store=job_store,
        http_client=http_client,
    )
    # The BYOK gate runs before the balance gate and the budget, so a BYOK-only account
    # gets the BYOK refusal and no budget row (SKY-960). A copy keeps the request as the
    # check reads it; the check runs the same gate again.
    gated = request.model_copy(deep=True)
    check_subscription_clis(gated)
    configs, _ = normalize_model_token_sources(gated)
    _admit_byok_models(
        job_store,
        user.username,
        configs,
        gated.reflection_model_settings,
        bool(gated.shinka and gated.shinka.novelty),
    )
    budgets = BudgetService(engine=job_store.engine)
    try:
        budget = budgets.find_by_creation_key(user.username, budget_key)
        if budget is None:
            # The same gate as the submit: a depleted account gets 402 before a budget exists.
            if not settings.local_mode:
                _enforce_balance(job_store, user.username, request.token_source)
            budget = budgets.create(
                user.username,
                max_cost_cents,
                idempotency_key=budget_key,
                uncapped=run_budget_uncapped(max_cost_cents),
                setup_in_total=not bills_setup_from_wallet(job_store.engine, user.username),
            )
    except BudgetError as error:
        raise budget_http_error(error) from error
    request.max_cost_cents = budget.total_cents
    response = checked_preflight(
        WizardPreflightRequest(
            scope="execution",
            workflow=_BLACKBOX_WORKFLOW,
            payload=request.model_dump(mode="json", by_alias=True),
            execution_budget_id=budget.id,
            execution_budget_revision=budget.revision,
        ),
        user,
        job_store,
    )
    answer = localize_preflight(response, locale).model_dump(mode="json", exclude_none=True)
    if response.may_advance:
        answer["next_tool"] = "repo_draft_submit"
        answer["note"] = (
            "Call repo_draft_submit with the same max_cost_cents, hardening_job_id and idempotency_key. "
            "The run then reuses this check and its budget."
        )
    elif response.status == "pending":
        answer["next_tool"] = "repo_draft_preflight"
        answer["retry_after_seconds"] = _PENDING_RETRY_SECONDS
    else:
        answer["next_tool"] = "repo_draft_review"
    return answer


def submit_draft(
    spec: dict[str, Any],
    draft_id: str,
    max_cost_cents: int,
    idempotency_key: str | None,
    user: AuthenticatedUser,
    *,
    job_store: Any,
    http_client: Callable[[], httpx.Client],
    hardening_job_id: str | None = None,
) -> dict[str, Any]:
    """Start the draft's run under a new execution budget of ``max_cost_cents``.

    Without a key, the key is the draft id plus a fingerprint of the draft,
    the limit and the hardening job. A retry of the same submit returns the
    first run, and a change to any of them starts a new one.

    Args:
        spec: The whole draft.
        draft_id: The draft.
        max_cost_cents: Spending limit the user agreed to.
        idempotency_key: Optional key; a repeat returns the original run.
        user: Account that runs it.
        job_store: Store that persists the run.
        http_client: Factory for the model catalog client.
        hardening_job_id: Optional metric-hardening job whose exploit suite the run ships.

    Returns:
        The submission, or ``status: in_progress`` while other usage on the
        account settles.

    Raises:
        ToolError: When the draft has issues, or the limit is below its floor.
        DomainError: 404 when the account has no such hardening job.
    """
    request, key, _budget_key = _ready_request(
        spec,
        draft_id,
        max_cost_cents,
        hardening_job_id,
        idempotency_key,
        user,
        job_store=job_store,
        http_client=http_client,
    )
    try:
        result = submit_repo_payload(request, job_store=job_store, current_user=user, idempotency_key=key)
    except DomainError as error:
        if error.code != "budget.pending":
            raise
        return {
            "status": "in_progress",
            "retry_after_seconds": _PENDING_RETRY_SECONDS,
            "detail": "Other usage on this account must settle first. Call repo_draft_submit again with the same arguments.",
        }
    return {**result.model_dump(mode="json"), "next_tool": "get_run"}


def judge_draft(
    spec: dict[str, Any],
    draft_id: str,
    max_cost_cents: int,
    candidate_commit: str | None,
    candidate_patch: str | None,
    user: AuthenticatedUser,
    *,
    job_store: Any,
    http_client: Callable[[], httpx.Client],
) -> dict[str, Any]:
    """Score one candidate against the draft's contract, in the judge session of these arguments.

    The first call opens the session: one budget of ``max_cost_cents`` and
    one run row. A later call with the same draft and limit scores in that
    session, and a retry with the same candidate replays the stored score.

    Args:
        spec: The whole draft.
        draft_id: The draft.
        max_cost_cents: Spending limit of the whole session.
        candidate_commit: A commit that descends from the pinned base, or ``None``.
        candidate_patch: A ``git diff`` against the pinned base, or ``None``.
        user: Account that pays.
        job_store: Store that holds the session, its budget and its evidence.
        http_client: Factory for the model catalog client.

    Returns:
        The scored answer, the ended answer, or ``status: in_progress``.

    Raises:
        ToolError: When the draft is not ready, the limit is too low, another
            session of the draft is open, or the session ended.
        JudgeError: When the candidate is refused or cannot be scored.
        JudgePendingError: While another request holds the session.
    """
    key = judge_key(draft_id, json_fingerprint({"spec": spec, "max_cost_cents": max_cost_cents}))
    session_id = job_store.find_job_by_idempotency_key(user.username, key)
    job = job_store.get_job(session_id) if session_id else None
    if job is not None and job.get("status") not in ("pending", "running"):
        raise ToolError(json.dumps({"code": "judge.session_ended", "detail": ENDED_DETAIL, "session_id": session_id}))
    # Not atomic: two first calls with different limits can open two sessions. Each budget
    # still caps its own spend, so that costs no money and gives no wrong score (SKY-696).
    if job is None and open_session_ids(job_store.engine, user.username, draft_id):
        raise ToolError(
            json.dumps(
                {
                    "code": "judge.limit_changed",
                    "detail": "This draft has an open judge session with another draft or max_cost_cents. "
                    "Send its arguments, or call stop_run with its session_id first.",
                    "session_ids": open_session_ids(job_store.engine, user.username, draft_id),
                }
            )
        )
    provider = repo_hosts.provider_of(spec.get("repository") or {})
    token = None
    # The Mac app's judge fetches with the Mac's own git access, never a Skynet token (SKY-1249).
    if git_access.method_for(provider) is None:
        if provider == github.PROVIDER:
            token = _github_token(job_store, user.username).token
        else:
            token = _github_token(job_store, user.username, provider).token
    if job is None or is_opening(job):
        request, key, budget_key = _ready_request(
            spec,
            draft_id,
            max_cost_cents,
            None,
            key,
            user,
            job_store=job_store,
            http_client=http_client,
            session_minimum=session_minimum_cents,
        )
        floor = repo_floor_cents(spec, http_client)[0]
        session_id = open_session(
            request,
            key,
            budget_key,
            user,
            job_store=job_store,
            token=token,
            floor_cents=floor,
            draft_id=draft_id,
            resume_id=session_id,
        )
    try:
        return judge_call(
            job_store,
            session_id,
            username=user.username,
            candidate_commit=candidate_commit,
            candidate_patch=candidate_patch,
            token=token,
        )
    except JudgeError as error:
        # A refused first call still opened the session; the client needs its id for stop_run.
        error.session_id = session_id
        raise


def _log_late_error(outcome: Future[dict[str, Any]]) -> None:
    """Log an unexpected error of a judge call that ended after the tool answered in_progress.

    A tool error is a refusal that the retry gets again, so it is not logged.
    Any other error's text can quote payload content, so the log holds only
    its type and the code frames.

    Args:
        outcome: The finished background work.
    """
    error = outcome.exception()
    if error is None or isinstance(error, ToolError):
        return
    frames = "".join(traceback.format_tb(error.__traceback__))
    logger.error("repo_judge_score failed after its answer with %s\n%s", type(error).__name__, frames)


def _track(key: tuple[Any, ...]) -> tuple[Future[dict[str, Any]], bool]:
    """Find the running score of this call key, or register a new one until it ends.

    Args:
        key: The user and the arguments that identify the call.

    Returns:
        The score's future, and whether it is new, so the caller must start it.
    """
    with _IN_FLIGHT_LOCK:
        running = _RUNNING.get(key)
        if running is not None:
            return running, False
        outcome: Future[dict[str, Any]] = Future()
        _IN_FLIGHT.add(outcome)
        _RUNNING[key] = outcome

    def release(done: Future[dict[str, Any]]) -> None:
        """Remove the ended score from the in-flight set and from the call keys.

        Args:
            done: The ended score's future.
        """
        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT.discard(done)
            if _RUNNING.get(key) is done:
                del _RUNNING[key]

    outcome.add_done_callback(release)
    return outcome, True


def drain_judge_scores(waited: float = 0.0) -> int:
    """Wait up to ``_DRAIN_SECONDS`` for the background judge scores to end.

    The app shutdown calls this, so a deploy does not kill a score before it
    stores its outcome.

    Args:
        waited: Seconds of the bound that the shutdown already used.

    Returns:
        How many scores still run at the bound.
    """
    with _IN_FLIGHT_LOCK:
        running = list(_IN_FLIGHT)
    if not running:
        return 0
    logger.info("Shutdown waits for %d judge score(s)", len(running))
    left = len(wait(running, timeout=max(0.0, _DRAIN_SECONDS - waited)).not_done)
    if left:
        logger.warning("Shutdown stopped waiting with %d judge score(s) still running", left)
    return left


def register_repo_tools(mcp: FastMCP, http_client: Callable[[], httpx.Client], *, job_store: Any) -> None:
    """Add the repository draft tools to the remote MCP server.

    Args:
        mcp: The remote MCP server.
        http_client: Factory for the model catalog client.
        job_store: Store that holds drafts, runs, budgets and connectors.
    """
    writes = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    def guarded(work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Run a tool body and turn service-layer errors into tool errors.

        Args:
            work: The tool body.

        Returns:
            The tool result.

        Raises:
            ToolError: For any service-layer error.
        """
        try:
            return work()
        except DomainError as error:
            raise _domain_tool_error(error) from error

    def save_step(draft_id: str, step: str, part: dict[str, Any] | None, check: StepCheck) -> dict[str, Any]:
        """Save one step's part of a draft, then check it and answer with feedback.

        Args:
            draft_id: The draft.
            step: The step name.
            part: The step's part; ``None`` removes it.
            check: Returns the issues, notes and extra answer fields for the saved draft.

        Returns:
            The step's feedback.
        """
        user = _user(SCOPE_WRITE)
        with Session(job_store.engine) as session:
            row = _load_draft(session, draft_id, user.username, lock=True)
            # A judge session pins the draft it scores against; a change would split its scores.
            if open_session_ids(job_store.engine, user.username, draft_id):
                raise ToolError(
                    json.dumps(
                        {
                            "code": "judge.session_open",
                            "detail": "A judge session of this draft is open. Call stop_run with its session_id "
                            "before you change the draft.",
                            "session_ids": open_session_ids(job_store.engine, user.username, draft_id),
                        }
                    )
                )
            spec = dict(row.spec or {})
            if part is None:
                spec.pop(step, None)
            else:
                # The part can hold a NUL, which PostgreSQL refuses.
                spec[step] = make_storable(part)
            row.spec = spec
            row.updated_at = _now()
            session.commit()
        try:
            issues, notes, extra = check(spec, user.username)
        except DomainError as error:
            raise _domain_tool_error(error) from error
        return _feedback(draft_id, spec, step, issues, notes, **extra)

    @mcp.tool(name="repo_draft_start", annotations=writes)
    def repo_draft_start(
        objective: Annotated[str, Field(min_length=1, max_length=4000, description="What the run should improve.")],
        name: Annotated[str | None, Field(max_length=200)] = None,
        description: Annotated[str | None, Field(max_length=280)] = None,
    ) -> dict[str, Any]:
        """Start a repository run draft. This is the first step of a repository optimization.

        The steps follow the run wizard: repository, data (optional), scorer,
        contract (unless the repository has an ascent.toml), models, engine,
        budget (optional), then review and submit. Every step
        answers with the issues it found and the next tool to call.
        """
        user = _user(SCOPE_WRITE)
        cutoff = _now() - _DRAFT_MAX_AGE
        spec = make_storable({"objective": objective.strip(), "name": name, "description": description})
        with Session(job_store.engine) as session:
            session.execute(
                delete(McpRunDraftModel).where(
                    McpRunDraftModel.username == user.username, McpRunDraftModel.updated_at < cutoff
                )
            )
            count = session.scalar(
                select(func.count()).select_from(McpRunDraftModel).where(McpRunDraftModel.username == user.username)
            )
            if (count or 0) >= _MAX_DRAFTS_PER_ACCOUNT:
                oldest = session.scalars(
                    select(McpRunDraftModel)
                    .where(McpRunDraftModel.username == user.username)
                    .order_by(McpRunDraftModel.updated_at)
                    .limit(int(count) - _MAX_DRAFTS_PER_ACCOUNT + 1)
                ).all()
                for row in oldest:
                    session.delete(row)
            row = McpRunDraftModel(username=user.username, spec=spec, updated_at=_now())
            session.add(row)
            session.commit()
            draft_id = row.id
        return _feedback(draft_id, spec, None, [], [], engines=engine_choices())

    @mcp.tool(name="repo_draft_set_repository", annotations=writes)
    def repo_draft_set_repository(
        draft_id: Annotated[str, Field(max_length=64)],
        repository: Annotated[str, Field(description="Repository path: owner/name, or group/subgroup/name on GitLab.")],
        editable_paths: Annotated[
            list[str],
            Field(min_length=1, max_length=200, description="Files and folders the run may change; '.' is all."),
        ],
        branch: Annotated[
            str | None, Field(max_length=255, description="Branch; empty for the default branch.")
        ] = None,
        commit: Annotated[str | None, Field(description="Full 40-character commit to start from.")] = None,
        setup_command: Annotated[
            str | None, Field(max_length=2000, description="Command that prepares the checkout; empty to infer it.")
        ] = None,
        provider: Annotated[Literal["github", "gitlab"], Field(description="Host of the repository.")] = "github",
    ) -> dict[str, Any]:
        """Set the repository on GitHub or GitLab, its branch or commit, and the paths the run may change.

        Skynet checks that the repository and every editable path exist.
        """
        try:
            source = BlackboxRepoSource(
                repository=repository, branch=branch, commit=commit, editable_paths=editable_paths, provider=provider
            )
        except ValidationError as error:
            raise ToolError("; ".join(_validation_issues(error))) from error
        part = {
            **source.model_dump(include={"repository", "branch", "commit", "editable_paths"}),
            **repo_hosts.git_kwargs(source.provider),
            "setup_command": setup_command,
        }

        # The contract step is required only without a repository file, so the
        # draft keeps what the host showed; a review reads the tree again.
        try:
            issues, notes, top_level, part["has_ascent_toml"] = repository_issues(
                job_store, _user(SCOPE_WRITE).username, part
            )
        except DomainError as error:
            raise _domain_tool_error(error) from error

        def check(_spec: dict[str, Any], _username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Answer with the repository check made before the save."""
            return issues, notes, {"top_level_paths": top_level}

        return save_step(draft_id, "repository", part, check)

    @mcp.tool(name="repo_draft_set_data", annotations=writes)
    def repo_draft_set_data(
        draft_id: Annotated[str, Field(max_length=64)],
        cases: Annotated[
            list[dict[str, Any]] | None,
            Field(
                max_length=2000,
                description='Small inline cases, each {"input": ..., "expected": ...}; "expected" is optional.'
                " The candidate gets only input; the scorer gets the whole case.",
            ),
        ] = None,
        staged_dataset_id: Annotated[
            str | None, Field(max_length=64, description="A dataset staged before, for more cases.")
        ] = None,
        input_fields: Annotated[list[str] | None, Field(description="Staged columns that form a case.")] = None,
        expected_field: Annotated[str | None, Field(description="Staged column with the expected answer.")] = None,
        split: Annotated[
            SplitFractions | None,
            Field(
                description="Train/validation/test fractions that sum to 1.0. Unset keeps 70/15/15;"
                ' {"train": 1.0, "val": 0.0, "test": 0.0} holds nothing out.'
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Set the cases the scorer runs on. Optional: skip it when the scorer needs no cases.

        Send no cases and no staged_dataset_id to remove the data step.
        """
        if cases and staged_dataset_id:
            raise ToolError("Send cases or staged_dataset_id, not both.")
        part = (
            {
                "cases": cases or None,
                "staged_dataset_id": staged_dataset_id,
                "input_fields": input_fields or [],
                "expected_field": expected_field,
                "split": split.model_dump() if split else None,
            }
            if cases or staged_dataset_id
            else None
        )

        def check(spec: dict[str, Any], username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Count the cases and check that a staged dataset exists."""
            data = spec.get("data")
            if not data:
                return [], ["The run has no cases. The scorer runs once on the whole repository."], {}
            if data.get("cases"):
                return case_shape_issues(data["cases"]), [f"The run has {len(data['cases'])} inline cases."], {}
            try:
                rows = staged_repo_cases(
                    data["staged_dataset_id"],
                    input_fields=data["input_fields"],
                    expected_field=data["expected_field"],
                    job_store=job_store,
                    username=username,
                )
            except DomainError as error:
                return [f"The staged dataset cannot be read ({error.code})."], [], {}
            return [], [f"The staged dataset has {len(rows)} cases."], {"case_example": rows[0] if rows else None}

        return save_step(draft_id, "data", part, check)

    @mcp.tool(name="repo_draft_set_scorer", annotations=writes)
    def repo_draft_set_scorer(
        draft_id: Annotated[str, Field(max_length=64)],
        metric_code: Annotated[
            str,
            Field(
                max_length=200_000,
                description="Leave empty when the ascent.toml [metric] entry is a command, such as "
                'entry = ["./metric.sh"]: the metric box runs that command. Otherwise Python that defines '
                "score(repo_path), score(repo_path, case) or "
                "score(repo_path, case, output=None), where output is what the ascent.toml [run] entry "
                "returned for the case and None when nothing ran. Add elapsed_s=None after output to get the "
                "entry's run time in seconds, which Skynet measures outside the version's code. It returns one "
                "object: {'score': float, 'feedback': str, 'scores': {name: {'score': float, 'feedback': str}}}. "
                "Only score is required; feedback is recommended. Any other form or key is an error.",
            ),
        ],
        timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 60,
    ) -> dict[str, Any]:
        """Set the scorer that grades each version of the repository: Python metric code, or none for a command.

        Skynet checks the code statically. It does not run it before the run starts.
        """
        part = {"metric_code": metric_code, "timeout_seconds": timeout_seconds}

        def check(spec: dict[str, Any], _username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Check the scorer code without running it."""
            issues, notes = draft_scorer_issues(metric_code, spec)
            return issues, notes, {}

        return save_step(draft_id, "scorer", part, check)

    @mcp.tool(name="repo_draft_contract_guide", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def repo_draft_contract_guide() -> dict[str, Any]:
        """Return the guide to the ascent.toml contract and a valid example file. It changes nothing.

        Read it before repo_draft_set_contract.
        """
        _user(SCOPE_READ)
        return {
            "note": "This is the guide of the app's setup agent. Read the repository with your own tools, and send "
            "the whole ascent.toml text to repo_draft_set_contract instead of the guide's write tools.",
            "guide": METRIC_GUIDE,
            "example": ASCENT_TOML_EXAMPLE,
            "next_tool": "repo_draft_set_contract",
        }

    @mcp.tool(name="repo_draft_set_contract", annotations=writes)
    def repo_draft_set_contract(
        draft_id: Annotated[str, Field(max_length=64)],
        ascent_toml: Annotated[
            str,
            Field(
                min_length=1,
                max_length=DRAFT_FILE_BYTES,
                description="The whole ascent.toml text, starting with version = 1. "
                "repo_draft_contract_guide gives the format.",
            ),
        ],
    ) -> dict[str, Any]:
        """Set the run's ascent.toml contract. Every run needs one, in the draft or in the repository.

        Skynet parses the file the way a run reads it. The run writes it over
        the repository's own file; the repository stays unchanged.
        """
        if not ascent_toml.strip():
            raise ToolError(CONSTRAINTS_REQUIRED)

        def check(_spec: dict[str, Any], _username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Parse the file the way a run reads it."""
            issues, notes = contract_issues(ascent_toml)
            return issues, notes, {}

        return save_step(draft_id, "contract", {"ascent_toml": ascent_toml}, check)

    @mcp.tool(name="repo_draft_set_models", annotations=writes)
    def repo_draft_set_models(
        draft_id: Annotated[str, Field(max_length=64)],
        reflection_model: Annotated[
            str, Field(min_length=1, max_length=200, description="Model of the coding agent that writes each version.")
        ],
        token_source: Annotated[
            TokenSource,
            Field(description="managed: Skynet pays and charges you; byok: your key."),
        ] = "managed",
        extra_models: Annotated[
            list[str],
            Field(max_length=BLACKBOX_MAX_EXTRA_REFLECTION_MODELS, description="More models for shinka_evolve only."),
        ] = [],  # noqa: B006 - FastMCP copies tool defaults per call.
        scorer_model: Annotated[
            str | None, Field(max_length=200, description="Model the scorer's llm() helper calls, if it uses one.")
        ] = None,
        provider_routing: Annotated[
            dict[str, dict[str, Any]],
            Field(
                max_length=BLACKBOX_MAX_EXTRA_REFLECTION_MODELS + 2,
                description=(
                    "Optional OpenRouter provider routing, keyed by a model name of this step. Each value has"
                    " order, only and ignore (lists of provider slugs), allow_fallbacks (default true) and"
                    f" sort ({', '.join(PROVIDER_SORTS)}). Only for managed models or an OpenRouter key."
                ),
            ),
        ] = {},  # noqa: B006 - FastMCP copies tool defaults per call.
    ) -> dict[str, Any]:
        """Set the models the run uses and who pays for their calls."""
        part = {
            "reflection_model": reflection_model.strip(),
            "token_source": token_source,
            "extra_models": [name.strip() for name in extra_models if name.strip()],
            "scorer_model": (scorer_model or "").strip() or None,
        }
        names = [
            part["reflection_model"],
            *part["extra_models"],
            *([part["scorer_model"]] if part["scorer_model"] else []),
        ]
        routing = parse_provider_routing(provider_routing, names)
        if routing:
            part["provider_routing"] = routing

        def check(spec: dict[str, Any], _username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Check that each platform-paid model has a price, and that each routing can reach OpenRouter."""
            issues, notes = model_issues(spec["models"], http_client)
            return [*issues, *routing_issues(spec["models"])], notes, {}

        return save_step(draft_id, "models", part, check)

    @mcp.tool(name="repo_draft_set_engine", annotations=writes)
    def repo_draft_set_engine(
        draft_id: Annotated[str, Field(max_length=64)],
        engine: Annotated[str, Field(max_length=64, description="An engine id from repo_draft_start's engines list.")],
    ) -> dict[str, Any]:
        """Set the optimization engine. A repository run uses exactly one engine."""

        def check(spec: dict[str, Any], _username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Check the engine against the repository catalog."""
            return engine_issues(spec), [], {}

        return save_step(draft_id, "engine", {"engine": engine.strip()}, check)

    @mcp.tool(name="repo_draft_set_budget", annotations=writes)
    def repo_draft_set_budget(
        draft_id: Annotated[str, Field(max_length=64)],
        max_scorer_runs: Annotated[
            int, Field(ge=1, le=100_000, description="Most scorer runs in the whole run.")
        ] = 200,
        max_iterations: Annotated[int | None, Field(ge=1, le=1000)] = None,
    ) -> dict[str, Any]:
        """Set how long the run searches. Optional: the default is 200 scorer runs.

        The money limit is not set here. repo_draft_submit takes it. The run
        stops early at the ``[outcome] target`` score in ascent.toml.
        """
        try:
            budget = BlackboxBudget(max_scorer_runs=max_scorer_runs, max_iterations=max_iterations)
        except ValidationError as error:
            raise ToolError("; ".join(_validation_issues(error))) from error

        def check(spec: dict[str, Any], _username: str) -> tuple[list[str], list[str], dict[str, Any]]:
            """Check the iteration limit against the engine."""
            return (engine_issues(spec) if "engine" in spec else []), [], {}

        return save_step(draft_id, "budget", budget.model_dump(exclude_none=True), check)

    @mcp.tool(name="repo_draft_review", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def repo_draft_review(draft_id: Annotated[str, Field(max_length=64)]) -> dict[str, Any]:
        """Check the whole draft again and price its smallest spending limit. It spends nothing.

        Show the user the limits and the balance, and ask them to agree to a
        max_cost_cents before repo_draft_submit.
        """
        user = _user(SCOPE_READ)
        with Session(job_store.engine) as session:
            spec = dict(_load_draft(session, draft_id, user.username).spec or {})
        try:
            issues, notes, price = review_draft(spec, user, job_store=job_store, http_client=http_client)
        except DomainError as error:
            raise _domain_tool_error(error) from error
        answer = _feedback(draft_id, spec, None, issues, notes, ready=not issues, **price)
        answer["draft"] = {key: value for key, value in spec.items() if key != "scorer"}
        if not issues:
            answer["next_tool"] = "repo_draft_submit"
            answer["optional_tool"] = "repo_draft_preflight"
            answer["note"] = "A run stops when it reaches max_cost_cents. Unused budget is released when the run ends."
        return answer

    @mcp.tool(
        name="repo_draft_preflight",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    def repo_draft_preflight(
        draft_id: Annotated[str, Field(max_length=64)],
        max_cost_cents: Annotated[int, Field(ge=1, le=1_000_000, description=_LIMIT_DESCRIPTION)],
        confirm: Annotated[bool, Field(description="True only after the user agreed to max_cost_cents.")],
        hardening_job_id: Annotated[
            str | None, Field(min_length=1, max_length=36, description="A metric-hardening job of this account.")
        ] = None,
        idempotency_key: Annotated[
            str | None, Field(max_length=128, description="Send the same key to repo_draft_submit.")
        ] = None,
    ) -> dict[str, Any]:
        """Run the setup check of the run before submit. It spends from the run's max_cost_cents.

        The check runs the repository, the scorer and the models once in the
        sandbox. Call repo_draft_review first and show the user its price.
        Send confirm=true only after the user agreed. A repo_draft_submit with
        the same arguments reuses this check and does not pay for it again.
        """
        if not confirm:
            raise ToolError(
                "Show the user max_cost_cents and the balance from repo_draft_review. Send confirm=true after they agree."
            )
        user = _user(SCOPE_WRITE)
        locale = _request_locale()
        with Session(job_store.engine) as session:
            spec = dict(_load_draft(session, draft_id, user.username).spec or {})
        return guarded(
            lambda: preflight_draft(
                spec,
                draft_id,
                max_cost_cents,
                hardening_job_id,
                idempotency_key,
                user,
                job_store=job_store,
                http_client=http_client,
                locale=locale,
            )
        )

    @mcp.tool(
        name="repo_draft_submit",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    def repo_draft_submit(
        draft_id: Annotated[str, Field(max_length=64)],
        max_cost_cents: Annotated[int, Field(ge=1, le=1_000_000, description=_LIMIT_DESCRIPTION)],
        confirm: Annotated[bool, Field(description="True only after the user agreed to max_cost_cents.")],
        idempotency_key: Annotated[
            str | None, Field(max_length=128, description="Send the same key to retry without a second run.")
        ] = None,
        hardening_job_id: Annotated[
            str | None,
            Field(
                min_length=1,
                max_length=36,
                description="A metric-hardening job of this account; the run's PR ships its exploit suite.",
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Start the repository run. It spends at most max_cost_cents from the account balance.

        Call repo_draft_review first and show the user its price. Send
        confirm=true only after the user agreed. If the result says
        in_progress, call again with the same arguments.
        """
        if not confirm:
            raise ToolError(
                "Show the user max_cost_cents and the balance from repo_draft_review. Send confirm=true after they agree."
            )
        user = _user(SCOPE_WRITE)
        with Session(job_store.engine) as session:
            spec = dict(_load_draft(session, draft_id, user.username).spec or {})
        return guarded(
            lambda: submit_draft(
                spec,
                draft_id,
                max_cost_cents,
                idempotency_key,
                user,
                job_store=job_store,
                http_client=http_client,
                hardening_job_id=hardening_job_id,
            )
        )

    @mcp.tool(
        name="repo_judge_score",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    def repo_judge_score(
        draft_id: Annotated[str, Field(max_length=64)],
        max_cost_cents: Annotated[
            int, Field(ge=1, le=1_000_000, description="Spending limit of the whole judge session, in cents.")
        ],
        confirm: Annotated[bool, Field(description="True only after the user agreed to max_cost_cents.")],
        candidate_commit: Annotated[
            str | None,
            Field(
                pattern=r"^[0-9a-f]{40}$",
                description="Full 40-character SHA of a pushed commit that descends from the draft's base commit.",
            ),
        ] = None,
        candidate_patch: Annotated[
            str | None,
            Field(max_length=MAX_PATCH_CHARS, description="A git diff against the draft's base commit."),
        ] = None,
    ) -> dict[str, Any]:
        """Score your own version of the repository against the draft's metric. It spends from max_cost_cents.

        Send exactly one of candidate_commit and candidate_patch. The first
        call opens a judge session with one budget of max_cost_cents, at
        least two times the draft's minimum (one call and the final score);
        later calls with the same draft_id and max_cost_cents score in it. Skynet
        reads ascent.toml at the base commit and refuses a version that
        changes it or a protected path. The answer has the score, the named
        scores and the feedback on the search cases only. A retry with the
        same arguments does not pay twice. An answer with status in_progress
        means: wait retry_after_seconds, then call again with the same
        arguments; a long score continues meanwhile. Only the budget or stop_run with
        session_id ends the session; the end scores the best version once on
        the held-out cases. Call repo_draft_review first and show the user its
        price. Send confirm=true only after the user agreed.
        """
        if not confirm:
            raise ToolError(
                "Show the user max_cost_cents and the balance from repo_draft_review. Send confirm=true after they agree."
            )
        if (candidate_commit is None) == (candidate_patch is None):
            raise ToolError("Send exactly one of candidate_commit and candidate_patch.")
        user = _user(SCOPE_WRITE)
        with Session(job_store.engine) as session:
            spec = dict(_load_draft(session, draft_id, user.username).spec or {})

        def run(outcome: Future[dict[str, Any]]) -> None:
            """Do the tool body in the background and hand its answer or error to ``outcome``.

            Args:
                outcome: Gets the answer or the error.
            """
            try:
                outcome.set_result(guarded(work))
            except BaseException as error:
                outcome.set_exception(error)

        def work() -> dict[str, Any]:
            """Score the candidate and turn the judge's refusals into tool answers.

            Returns:
                The judge answer, or ``status: in_progress``.

            Raises:
                ToolError: When the judge refuses the call.
            """
            try:
                return judge_draft(
                    spec,
                    draft_id,
                    max_cost_cents,
                    candidate_commit,
                    candidate_patch,
                    user,
                    job_store=job_store,
                    http_client=http_client,
                )
            except JudgeError as error:
                answer = {"code": error.code, "detail": error.detail, "session_id": error.session_id}
                raise ToolError(json.dumps(answer)) from error
            except (JudgePendingError, DomainError) as error:
                if isinstance(error, DomainError) and error.code != "budget.pending":
                    raise
                return {
                    "status": "in_progress",
                    "retry_after_seconds": _PENDING_RETRY_SECONDS,
                    "detail": f"{error} Call repo_judge_score again with the same arguments."
                    if isinstance(error, JudgePendingError)
                    else "Other usage on this account must settle first. Call repo_judge_score again with the same arguments.",
                }

        # The work keeps going after the answer and stores its outcome as the call's evidence, so a
        # retry replays it. While it runs, a poll with the same arguments waits on it and starts no
        # new work. The key holds a digest of the patch, never its text.
        patch_digest = None if candidate_patch is None else hashlib.sha256(candidate_patch.encode()).hexdigest()
        key = (
            user.username,
            draft_id,
            json_fingerprint({"spec": spec}),
            max_cost_cents,
            candidate_commit,
            patch_digest,
        )
        outcome, new = _track(key)
        if new:
            try:
                Thread(target=run, args=(outcome,), daemon=True, name="repo-judge-score").start()
            except BaseException as error:
                # Only ``run`` resolves the future; without this, the key stays taken until a restart.
                outcome.set_exception(error)
                raise
        wait([outcome], timeout=_JUDGE_ANSWER_SECONDS)
        if outcome.done():
            return outcome.result()
        if new:
            outcome.add_done_callback(_log_late_error)
        return {
            "status": "in_progress",
            "retry_after_seconds": _PENDING_RETRY_SECONDS,
            "detail": "The candidate is still being scored. Call repo_judge_score again with the same arguments.",
        }
