"""Shared helpers used by the domain routers.

Contains the small number of functions, constants, and caches that were
closures inside ``create_app`` but are needed by more than one extracted
router. Kept under a leading underscore to signal "package-internal".
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, or_, select
from sqlalchemy.orm import Session

from ...async_tasks import cancel_and_wait
from ...billing import StripeBillingService
from ...billing.credential_safety import scrub_model_config
from ...billing.metering import estimate_run_cents, meter_llm_run
from ...config import settings
from ...constants import (
    OPTIMIZATION_TYPE_BLACKBOX,
    PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE,
    PAYLOAD_OVERVIEW_SEED,
    TOKEN_SOURCE_BYOK,
    TOKEN_SOURCE_MANAGED,
    WORKER_RESTART_CAUSE,
)
from ...models import (
    OptimizationStatus,
    OptimizationSummaryResponse,
)
from ...models.results import result_scores
from ...service_gateway.language_models import reported_usage, usage_by_model_from_history
from ...service_gateway.optimization.blackbox.repo_constraints import MINIMIZE
from ...storage.models import ContinuousCycleModel, ContinuousPlanModel
from ...worker.repo_staging import is_repo_payload
from ..auth import AuthenticatedUser, is_admin
from ..converters import (
    compute_elapsed,
    job_owner,
    overview_to_base_fields,
    parse_overview,
    parse_timestamp,
    status_to_job_status,
)
from ..errors import DomainError
from ..sharing_access import (
    MEMBER_ROLES,
    ShareRole,
    get_grant,
    list_grants_for_user,
    role_rank,
)

logger = logging.getLogger(__name__)

_USER_FACING_OPTIMIZATION_TYPES = frozenset({OPTIMIZATION_TYPE_BLACKBOX})


def enforce_llm_balance(job_store, username: str, spent_cents: int = 0) -> None:
    """Refuse an interactive LLM turn for an account below the minimum turn balance.

    The turn-surface twin of the submit gate: agent chats
    spend managed tokens and are billed only after the
    turn, so the account must hold at least
    ``settings.interactive_min_balance_cents`` (never less than one cent)
    before the LLM call. Otherwise a 1-cent balance could buy a turn costing
    far more, with the overrun absorbed at the balance floor. A store with no
    SQL engine (legacy/in-memory) skips the gate, matching the submit path.

    Args:
        job_store: Job-store instance whose ORM engine backs the billing tables.
        username: Account attempting the turn.
        spent_cents: Cents the turn spent so far and did not bill yet. A
            subagent's check counts them, since billing waits for the turn's end.

    Raises:
        DomainError: 402 when the account's spendable balance, less
            ``spent_cents``, is below the minimum turn balance (including
            accounts carrying refund debt).
    """
    engine = getattr(job_store, "engine", None)
    if engine is None or not username:
        return
    floor = max(1, settings.interactive_min_balance_cents)
    if StripeBillingService(engine=engine).spendable_cents(username) - spent_cents >= floor:
        return
    raise DomainError("billing.insufficient_funds", status=402)


async def stream_with_llm_metering(
    source: AsyncIterable[dict[str, Any]],
    *,
    job_store,
    username: str,
    description: str,
    usage_sink: list,
    token_source: str = TOKEN_SOURCE_MANAGED,
    cli_turn: bool = False,
    account: Callable[[], dict[str, Any] | None] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Mirror SSE events and meter the turn's LLM usage when the stream ends.

    Wraps a turn's event stream; on teardown — normal completion, error, or
    the client dropping the SSE connection mid-turn — it debits and
    Stripe-meters whatever usage the LMs in ``usage_sink`` accumulated. The
    sink is harvested in ``finally`` (not on the ``done`` event) because the
    frontend routinely tears streams down early, and a ``MeteredLM``'s running
    totals are current at any point. The synchronous billing write is
    offloaded to a worker thread, mirroring the persistence wrapper.

    Args:
        source: Upstream async event stream for one turn.
        job_store: Job-store whose engine backs the billing tables; a store
            without an engine streams unmetered.
        username: Account the turn is billed to.
        description: Ledger-row label for the charge (e.g. ``"Agent chat"``).
        usage_sink: List the run function appends its ``MeteredLM``(s) to.
        token_source: Billing source for this interactive model call.
        cli_turn: Whether the turn's own model calls run on a host CLI, so
            ``usage_sink`` holds only its subagents. The shown cost then adds
            the CLI's own estimate; the debit never does.
        account: Reads who pays for the turn, for the message details. It runs in a
            worker thread when the turn ends.

    Yields:
        The upstream events; a ``done`` event gains a ``stats`` block with the
        turn's token usage, cost and timing. Its ``final_answer_at`` is the
        wall-clock epoch ms of the first reply token after the last tool call:
        the chat's time separators read it, as Codex reads the start of a
        turn's final answer. When model calls made after
        ``done`` (late thinking labels) changed the usage, one last
        ``turn_stats`` event carries the full block, so the shown cost is
        what gets debited.
    """
    started = time.monotonic()
    first_token_at: float | None = None
    final_answer_at: int | None = None
    answer_open = False
    done_stats: dict[str, Any] | None = None
    cli_cost_usd: float | None = None
    cli_tokens: dict[str, int | None] = {}
    try:
        async for event in source:
            name = event.get("event")
            data = event.get("data")
            # A subagent's text streams with parent_id; it is not the parent's reply.
            nested = isinstance(data, dict) and bool(data.get("parent_id"))
            if name == "message_patch" and not nested:
                if first_token_at is None:
                    first_token_at = time.monotonic()
                if not answer_open:
                    answer_open = True
                    final_answer_at = round(time.time() * 1000)
            elif name in ("tool_start", "tool_end", "message_reset"):
                # Text that a tool call follows, or that the agent takes back, is not the final answer.
                answer_open = False
            elif name == "context_usage" and isinstance(data, dict) and not nested:
                cost = data.get("cost_usd")
                cli_cost_usd = cost if isinstance(cost, (int, float)) else cli_cost_usd
                cli_tokens = data.get("turn_tokens") or cli_tokens
            elif name == "done" and isinstance(event.get("data"), dict):
                done_stats = _turn_stats(usage_sink, token_source, started, first_token_at)
                _add_own_calls(done_stats, token_source, cli_cost_usd, cli_tokens, cli_turn=cli_turn)
                done_stats["final_answer_at"] = final_answer_at
                if account is not None:
                    done_stats["account"] = await asyncio.to_thread(account)
                event = {**event, "data": {**event["data"], "stats": done_stats}}
            yield event
        if done_stats is not None:
            final = _turn_stats(usage_sink, token_source, started, first_token_at)
            _add_own_calls(final, token_source, cli_cost_usd, cli_tokens, cli_turn=cli_turn)
            if any(final[key] != done_stats[key] for key in _USAGE_KEYS):
                # Timings stay as of ``done``: the reply was over by then.
                yield {"event": "turn_stats", "data": {"stats": {**done_stats, **{k: final[k] for k in _USAGE_KEYS}}}}
    finally:
        engine = getattr(job_store, "engine", None)
        if engine is not None and usage_sink:
            for billing, lms in _lms_by_source(usage_sink, token_source).items():
                try:
                    await asyncio.to_thread(
                        meter_llm_run,
                        engine,
                        username,
                        lms,
                        description=description,
                        token_source=billing,
                    )
                except Exception:
                    logger.exception("LLM turn metering failed for %s", username)


# The stats that a model call made after ``done`` can change.
_TOKEN_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")
_USAGE_KEYS = (*_TOKEN_KEYS, "cents", "own_key_usd", "cost_partial")


def _add_own_calls(
    stats: dict[str, Any],
    token_source: str,
    cost_usd: float | None,
    tokens: dict[str, int | None],
    *,
    cli_turn: bool,
) -> None:
    """Add the turn's own model calls to stats that hold only the calls of ``usage_sink``.

    Args:
        stats: The stats to change.
        token_source: The turn's billing source.
        cost_usd: The cost the turn reported for its own calls, or ``None``.
        tokens: The token totals of a CLI's own calls; empty when the CLI reported none.
        cli_turn: Whether a host CLI made the turn's own calls.
    """
    # An own-key turn's cost is in ``own_key_usd``: ``cents`` holds no money that Skynet did not charge for it.
    if cost_usd is not None and (cli_turn or (stats["cents"] is None and token_source != TOKEN_SOURCE_BYOK)):
        stats["cents"] = (stats["cents"] or 0) + cost_usd * 100
    if not cli_turn:
        return
    stats["cost_partial"] = stats["cost_partial"] or cost_usd is None
    subagents = stats["input_tokens"] is not None
    stats["reply_output_tokens"] = tokens.get("output_tokens")
    for key in _TOKEN_KEYS:
        own = tokens.get(key)
        # The subagents' tokens alone would look like the whole turn.
        if own is None or (subagents and stats[key] is None):
            stats[key] = None
        else:
            stats[key] = own + (stats[key] or 0)


def _lms_by_source(usage_sink: list, token_source: str) -> dict[str, list]:
    """Group a turn's LMs by the billing source each one is metered under.

    A Mac app subagent can run on another source than its parent turn, so its
    LM carries its own ``token_source``; every other LM bills as the turn does.

    Args:
        usage_sink: The turn's LM objects.
        token_source: The turn's billing source.

    Returns:
        The LMs of each source, the turn's source first.
    """
    groups: dict[str, list] = {token_source: []}
    for lm in usage_sink:
        own = getattr(lm, "token_source", None)
        groups.setdefault(own if own in (TOKEN_SOURCE_MANAGED, TOKEN_SOURCE_BYOK) else token_source, []).append(lm)
    return {source: lms for source, lms in groups.items() if lms}


def _turn_stats(
    usage_sink: list,
    token_source: str,
    started: float,
    first_token_at: float | None,
) -> dict[str, Any]:
    """Summarize a finished turn for the reply's info popover.

    Args:
        usage_sink: The turn's LM objects.
        token_source: Billing source, so the cost matches what gets debited.
        started: ``time.monotonic()`` when the stream opened.
        first_token_at: ``time.monotonic()`` of the first reply token, if any.

    Returns:
        Token counts (``None`` when untracked), cents and millisecond timings.
        ``own_key_usd`` is what providers reported for calls on the user's own
        keys, which Skynet does not charge. ``cost_partial`` tells that such a
        call reported no cost, so the known cost is only a part.
        ``reply_output_tokens`` leaves out LMs marked ``side_call`` (such as
        thinking labels), which run beside the reply and would inflate its speed.
    """
    now = time.monotonic()
    breakdown = usage_by_model_from_history(*usage_sink) if usage_sink else None
    input_tokens = sum(pair[0] for pair in breakdown.values()) if breakdown else None
    output_tokens = sum(pair[1] for pair in breakdown.values()) if breakdown else None
    reply_lms = [lm for lm in usage_sink if not getattr(lm, "side_call", False)]
    reply_breakdown = usage_by_model_from_history(*reply_lms) if reply_lms else None
    reported = reported_usage(*usage_sink)
    own_key_lms = _lms_by_source(usage_sink, token_source).get(TOKEN_SOURCE_BYOK, [])
    own_key_usd = reported_usage(*own_key_lms).cost_usd
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": reported.cached_input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reported.reasoning_tokens,
        "own_key_usd": own_key_usd,
        "cost_partial": own_key_usd is None and usage_by_model_from_history(*own_key_lms) is not None,
        "reply_output_tokens": sum(pair[1] for pair in reply_breakdown.values()) if reply_breakdown else None,
        "cents": (
            sum(estimate_run_cents(lms, billing) for billing, lms in _lms_by_source(usage_sink, token_source).items())
            if breakdown
            else None
        ),
        "duration_ms": round((now - started) * 1000),
        "ttft_ms": round((first_token_at - started) * 1000) if first_token_at is not None else None,
    }


# Idle gap after which the SSE serializer emits a comment line to keep the
# connection alive through proxy/LB idle timeouts (commonly 30-60s).
SSE_KEEPALIVE_SECONDS = 15.0


async def sse_from_events(
    source: AsyncIterable[dict[str, Any]],
) -> AsyncIterator[str]:
    """Serialize an ``{event, data}`` async iterable as Server-Sent Events.

    Every SSE route in this codebase shares the same formatting contract:
    each yielded mapping has an ``event`` name and a ``data`` dict that is
    JSON-encoded (``ensure_ascii=False``) and emitted as
    ``"event: <name>\\ndata: <json>\\n\\n"``. Centralising it here lets
    route handlers stay free of nested ``event_generator`` closures.

    A ``: keep-alive`` comment is emitted whenever the source stays quiet for
    ``SSE_KEEPALIVE_SECONDS`` — a model with a long time-to-first-token
    otherwise leaves the connection idle long enough for an intermediary
    (ingress/LB idle timeout) to silently drop it mid-turn.

    A mapping that also carries an ``id`` gets an ``id: <id>`` line, which a
    resumable stream's client echoes back to resume after that event.

    Args:
        source: Async iterable yielding ``{"event": str, "data": dict}``
            mappings, optionally with an ``id``.

    Yields:
        SSE-formatted strings ready for ``StreamingResponse``.
    """
    iterator = aiter(source)
    next_event: asyncio.Task | None = None
    try:
        while True:
            if next_event is None:
                next_event = asyncio.ensure_future(anext(iterator))
            done, _ = await asyncio.wait({next_event}, timeout=SSE_KEEPALIVE_SECONDS)
            if not done:
                yield ": keep-alive\n\n"
                continue
            # The reader gets a failed step's error, so the ``finally`` must not log it too.
            step, next_event = next_event, None
            try:
                event = step.result()
            except StopAsyncIteration:
                return
            name = event["event"]
            payload = json.dumps(event["data"], ensure_ascii=False, default=str)
            event_id = event.get("id")
            prefix = f"id: {event_id}\n" if event_id is not None else ""
            yield f"{prefix}event: {name}\ndata: {payload}\n\n"
    finally:
        if next_event is not None:
            await cancel_and_wait(next_event)


def strip_api_key(d: dict) -> dict:
    """Return a deep copy of a model configuration without credentials.

    Args:
        d: Model settings that may contain inline or nested credential fields.

    Returns:
        A copy safe for persistence and API responses.
    """
    return scrub_model_config(d)


def stable_seed(optimization_id: str) -> int:
    """Derive a process-stable 31-bit RNG seed from an optimization id.

    Python's built-in :func:`hash` is salted per process via
    ``PYTHONHASHSEED``, so the same id maps to a different int in every
    worker. SHA256 truncated to 31 bits keeps the same numeric shape but is
    byte-stable across processes.

    Args:
        optimization_id: Optimization identifier to derive a seed from.

    Returns:
        A non-negative ``int`` strictly less than ``2 ** 31``.
    """
    digest = hashlib.sha256(optimization_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % (2**31)


def _grant_role(job_store, optimization_id: str, username: str) -> ShareRole | None:
    """Resolve a member grant's role for ``username`` on an optimization.

    Opens a short-lived session on the job store's SQLAlchemy engine to read
    the ``optimization_share_grants`` row. Job stores without an ``engine``
    (the in-memory/local store used in tests and offline mode) carry no grant
    table, so this returns ``None`` and access falls back to owner/admin only.

    Args:
        job_store: Job-store whose ``engine`` backs the grant table.
        optimization_id: Optimization the grant would apply to.
        username: Caller's username (compared case-insensitively by the query).

    Returns:
        The grant's :class:`ShareRole`, or ``None`` when there is no grant or
        the store exposes no grant-bearing engine.
    """
    engine = getattr(job_store, "engine", None)
    if engine is None:
        return None
    with Session(engine) as session:
        grant = get_grant(session, optimization_id, username)
    if grant is not None and grant.role in MEMBER_ROLES:
        return ShareRole(grant.role)
    return None


def load_job_with_role(
    job_store,
    optimization_id: str,
    user: AuthenticatedUser,
    *,
    include_payload: bool = True,
) -> tuple[dict[str, Any], ShareRole]:
    """Load a job row and resolve the caller's effective role on it.

    Access is granted to the owner, any admin, or an invited member (Google-
    Drive-style grants — see :mod:`core.api.sharing_access`). A caller with no
    ownership and no grant gets 404 (not 403): not leaking existence keeps
    unauthorized observers from confirming an ID exists.

    Args:
        job_store: Job-store the row is read from.
        optimization_id: Optimization id to load.
        user: Authenticated caller.
        include_payload: When ``False``, the row's ``payload`` JSONB is never
            materialized — the status-poll endpoint passes ``False`` because
            its response carries no raw payload.

    Returns:
        ``(job_row, effective_role)`` where ``effective_role`` is
        :attr:`ShareRole.owner` for the creator/admin or the member grant's tier.

    Raises:
        DomainError: 404 when the id is unknown or the caller has no access.
    """
    try:
        # Narrow through get_job_no_payload so store doubles that predate the
        # kwarg fall back to the full read instead of a TypeError.
        if include_payload:
            job_data = job_store.get_job(optimization_id)
        else:
            job_data = get_job_no_payload(job_store, optimization_id)
    except KeyError:
        raise DomainError("optimization.not_found", status=404, optimization_id=optimization_id) from None
    return job_data, _effective_role(job_store, optimization_id, user, job_data)


def _effective_role(job_store, optimization_id: str, user: AuthenticatedUser, job_data: dict[str, Any]) -> ShareRole:
    """Resolve the caller's effective role on a job row that is already loaded.

    Args:
        job_store: Job-store whose engine backs the grant table.
        optimization_id: Optimization the row belongs to.
        user: Authenticated caller.
        job_data: The job row.

    Returns:
        :attr:`ShareRole.owner` for the creator/admin or the member grant's tier.

    Raises:
        DomainError: 404 when the caller has no access.
    """
    overview = parse_overview(job_data)
    optimization_type = (
        overview.get(PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE)
        or job_data.get("optimization_type")
        or OPTIMIZATION_TYPE_BLACKBOX
    )
    if optimization_type not in _USER_FACING_OPTIMIZATION_TYPES:
        raise DomainError("optimization.not_found", status=404, optimization_id=optimization_id)
    if is_admin(user):
        return ShareRole.owner
    owner = job_owner(job_data)
    username = user.username.strip().lower()
    if owner is not None and owner == username:
        return ShareRole.owner
    role = _grant_role(job_store, optimization_id, username)
    if role is not None:
        return role
    raise DomainError("optimization.not_found", status=404, optimization_id=optimization_id)


def load_job_for_user(
    job_store,
    optimization_id: str,
    user: AuthenticatedUser,
) -> dict[str, Any]:
    """Load a job row, enforcing access (owner, admin, or invited member).

    The viewer-floor gate: any caller with access (owner / admin / a grant of
    any tier) gets the row; everyone else 404s. Routes that mutate require a
    higher tier — see :func:`require_role_at_least`.

    Args:
        job_store: Job-store the row is read from.
        optimization_id: Optimization id to load.
        user: Authenticated caller.

    Returns:
        The raw job-row mapping.

    Raises:
        DomainError: 404 when the id is unknown or the caller has no access.
    """
    job_data, _role = load_job_with_role(job_store, optimization_id, user)
    return job_data


def load_job_without_payload(
    job_store, optimization_id: str, user: AuthenticatedUser, *, include_result: bool = True
) -> dict[str, Any]:
    """Load a job row like :func:`load_job_for_user`, but leave the payload in the database.

    The access decision is the same for every row: the payload's ``username``
    comes along on its own, so :func:`job_owner` sees the values it always saw.

    Args:
        job_store: Job-store the row is read from; one without the narrow read
            falls back to the full row.
        optimization_id: Optimization id to load.
        user: Authenticated caller.
        include_result: When ``False``, the result stays in the database too.

    Returns:
        The raw job-row mapping, with ``payload`` as ``None`` after a narrow read.

    Raises:
        DomainError: 404 when the id is unknown or the caller has no access.
    """
    read = getattr(job_store, "get_job_and_payload_username", None)
    if not callable(read):
        return load_job_for_user(job_store, optimization_id, user)
    try:
        job_data, payload_username = read(optimization_id, include_result=include_result)
    except KeyError:
        raise DomainError("optimization.not_found", status=404, optimization_id=optimization_id) from None
    _effective_role(job_store, optimization_id, user, {**job_data, "payload": {"username": payload_username}})
    return job_data


def require_role_at_least(
    job_store,
    optimization_id: str,
    user: AuthenticatedUser,
    minimum: ShareRole,
) -> tuple[dict[str, Any], ShareRole]:
    """Load a job row, requiring the caller's effective role to meet ``minimum``.

    A caller with access but below the required tier (e.g. a viewer hitting a
    delete route) gets 403 — they already know the run exists, so hiding it as
    404 would be misleading. A caller with no access at all still 404s (via
    :func:`load_job_with_role`).

    Args:
        job_store: Job-store the row is read from.
        optimization_id: Optimization id to load.
        user: Authenticated caller.
        minimum: The lowest :class:`ShareRole` permitted to proceed.

    Returns:
        ``(job_row, effective_role)`` for a caller meeting the tier.

    Raises:
        DomainError: 404 when unknown/inaccessible; 403 when the caller has
            access but a role below ``minimum``.
    """
    job_data, role = load_job_with_role(job_store, optimization_id, user)
    if role_rank(role) < role_rank(minimum):
        raise DomainError(
            "optimization.insufficient_role",
            status=403,
            optimization_id=optimization_id,
            required=str(minimum),
            role=str(role),
        )
    return job_data, role


def grant_roles_for(job_store, optimization_ids: list[str], username: str) -> dict[str, str]:
    """Batch-resolve the caller's grant roles across many optimizations.

    One query for the whole id set (see :func:`list_grants_for_user`); stores
    without a grant-bearing ``engine`` return ``{}``.

    Args:
        job_store: Job-store whose ``engine`` backs the grant table.
        optimization_ids: Ids to scope the lookup to.
        username: Caller's username.

    Returns:
        ``{optimization_id: role}`` for the caller's intersecting grants.
    """
    engine = getattr(job_store, "engine", None)
    if engine is None:
        return {}
    with Session(engine) as session:
        return list_grants_for_user(session, optimization_ids, username)


def automated_run_ids(job_store, optimization_ids: list[str]) -> set[str]:
    """Return the runs that belong to a continuous plan.

    A run belongs when a plan was enabled from it, it is a plan's current
    version, or a plan's scheduled check started it.

    Args:
        job_store: Job-store whose ``engine`` backs the plan tables.
        optimization_ids: Runs to look up.

    Returns:
        The ids among ``optimization_ids`` that belong to a plan; empty for stores without an engine.
    """
    engine = getattr(job_store, "engine", None)
    if engine is None or not optimization_ids:
        return set()
    wanted = set(optimization_ids)
    with Session(engine) as session:
        plans = session.execute(
            select(ContinuousPlanModel.source_optimization_id, ContinuousPlanModel.incumbent_optimization_id).where(
                or_(
                    ContinuousPlanModel.source_optimization_id.in_(wanted),
                    ContinuousPlanModel.incumbent_optimization_id.in_(wanted),
                )
            )
        ).all()
        started = session.scalars(
            select(ContinuousCycleModel.optimization_id).where(ContinuousCycleModel.optimization_id.in_(wanted))
        ).all()
    return wanted & ({run for pair in plans for run in pair} | set(started))


def get_job_no_payload(job_store, optimization_id: str) -> dict[str, Any]:
    """Read a job row without materializing its payload when the store can.

    Bulk ownership/metadata paths only read the overview and owner, so the
    (potentially multi-MB) payload JSONB is skipped on stores that support the
    narrowing kwarg; older store doubles fall back to the full read.

    Args:
        job_store: Job-store to read from.
        optimization_id: Row to fetch.

    Returns:
        The job row (``payload`` reported as ``None`` when deferred).

    Raises:
        KeyError: When the job does not exist.
    """
    try:
        return job_store.get_job(optimization_id, include_payload=False)
    except TypeError:
        return job_store.get_job(optimization_id)


def filter_ids_at_least(
    job_store,
    optimization_ids: list[str],
    user: AuthenticatedUser,
    minimum: ShareRole,
) -> tuple[list[str], list[str]]:
    """Split ids into ``(allowed, denied)`` by whether the caller meets ``minimum``.

    The bulk-action counterpart of :func:`require_role_at_least`: admins keep
    every id; otherwise an id is allowed when the caller is its owner or holds a
    grant whose tier is at least ``minimum``. Unknown ids and below-tier ids land
    in ``denied`` so the caller can mark them skipped.

    Args:
        job_store: Job-store used to read each row's owner.
        optimization_ids: Already-deduplicated list of ids.
        user: Authenticated caller.
        minimum: The lowest :class:`ShareRole` permitted per id.

    Returns:
        ``(allowed, denied)``.
    """
    if is_admin(user):
        return list(optimization_ids), []
    username = user.username.strip().lower()
    min_rank = role_rank(minimum)
    granted = grant_roles_for(job_store, optimization_ids, username)
    allowed: list[str] = []
    denied: list[str] = []
    for oid in optimization_ids:
        try:
            job_data = get_job_no_payload(job_store, oid)
        except KeyError:
            denied.append(oid)
            continue
        owner = job_owner(job_data)
        if owner is not None and owner == username:
            role: ShareRole | None = ShareRole.owner
        else:
            grant_role = granted.get(oid)
            role = ShareRole(grant_role) if grant_role in MEMBER_ROLES else None
        if role is not None and role_rank(role) >= min_rank:
            allowed.append(oid)
        else:
            denied.append(oid)
    return allowed, denied


def _mb(num_bytes: int) -> float:
    """Return ``num_bytes`` as megabytes rounded to one decimal for messages."""
    return round(num_bytes / (1024 * 1024), 1)


def enforce_job_quota(job_store, username: str, incoming_jobs: int = 1) -> None:
    """Raise if creating ``incoming_jobs`` would put the user over their saved-job cap.

    The cap resolves through the store's live admin override, then the Skynet
    Pro cap, then ``max_jobs_per_user``; an override of ``None`` means
    unlimited. Runs beside :func:`enforce_storage_quota`, which bounds bytes
    rather than rows.

    Args:
        job_store: Store exposing ``count_jobs`` and, when it has a database,
            ``get_effective_user_quota``.
        username: The user creating the jobs.
        incoming_jobs: How many jobs the request creates (a clone may make several).

    Raises:
        DomainError: ``quota.reached`` (HTTP 409) when the user would exceed the cap.
    """
    resolver = getattr(job_store, "get_effective_user_quota", None)
    quota = resolver(username) if callable(resolver) else settings.get_user_quota(username)
    if quota is None:
        return
    if job_store.count_jobs(username=username) + incoming_jobs > quota:
        raise DomainError("quota.reached", status=409, quota=quota)


def enforce_storage_quota(job_store, username: str, incoming_bytes: int, connection: Connection | None = None) -> None:
    """Raise if persisting ``incoming_bytes`` would exceed the storage budget.

    The unified per-user storage total (jobs, datasets, logs, agent chats,
    staged uploads, embeddings) plus the incoming write is compared against the
    user's effective byte budget. This is the single gate that supersedes the
    legacy per-job count cap and the per-library dataset quota.

    Args:
        job_store: Store exposing ``get_effective_user_storage_quota`` and
            ``compute_user_storage``.
        username: The user the budget belongs to.
        incoming_bytes: Size of the not-yet-persisted write (payload or dataset).
        connection: The open connection of a caller that holds a lock. The check then reads on it, because a second
            connection from the pool can wait for the callers that wait for the lock.

    Raises:
        DomainError: ``user.storage.quota_exceeded`` (HTTP 409) when the user's
            total would cross their budget.
    """
    on = {} if connection is None else {"connection": connection}
    quota = job_store.get_effective_user_storage_quota(username, **on)
    used = job_store.compute_user_storage(username, **on).total
    if used + incoming_bytes <= quota:
        return
    raise DomainError(
        "user.storage.quota_exceeded",
        status=409,
        used_mb=_mb(used),
        quota_mb=_mb(quota),
        incoming_mb=_mb(incoming_bytes),
    )


def is_resumable(job_store: Any, job_data: dict) -> bool:
    """Return whether a stopped run can be resumed in place.

    True only for the narrow cases the Resume affordance targets: a terminal
    ``failed``/``cancelled`` run that still has attempts left under
    ``job_max_attempts``, a manually ``paused`` run, or a run ``stopped`` at
    its spending limit, each with a saved GEPA checkpoint. A top-level run the
    orphan sweep stopped as interrupted needs no checkpoint: it starts again
    from the beginning. The cheap, indexed checkpoint lookup is gated behind
    the status/attempts checks so list pages query only the few candidate rows,
    never the whole page. A stored text or agent run never offers Resume (SKY-834).

    Args:
        job_store: The job store used to read the payload target of a row
            without its payload, which finds a retired run, and to test for a
            saved checkpoint.
        job_data: Raw job row from the store.

    Returns:
        ``True`` when the run should offer Resume rather than Restart.
    """
    optimization_id = _resume_candidate_id(job_data)
    # The detail page loads the row without the payload, so the target check reads it here (SKY-834).
    if not optimization_id or optimization_id in _retired_list_ids(job_store, [job_data]):
        return False
    return _has_resumable_state(job_store, optimization_id) or _restarts_from_beginning(job_store, job_data)


def is_interrupted_stop(job_data: dict) -> bool:
    """Return whether the orphan sweep stopped the run because its usage did not settle.

    A resume of such a run may start again without a checkpoint. The marker
    stays while that resume waits for the usage.

    Args:
        job_data: Raw job row from the store.

    Returns:
        ``True`` when the run's recovery carries the interrupted budget generation.
    """
    recovery = job_data.get("recovery")
    return isinstance(recovery, dict) and recovery.get("interrupted_budget_generation") is not None


def is_worker_restart_stop(job_data: dict) -> bool:
    """Return whether an interrupted stop came from a worker restart, not from the run.

    Only then is a resume recovery that neither uses up an attempt nor meets
    the cap. A crash also ends in an interrupted stop, and a marker without a
    cause predates this check, so both still count, or a run that keeps
    crashing its worker would loop forever.

    Args:
        job_data: Raw job row from the store.

    Returns:
        ``True`` for an interrupted stop whose recovery cause is a worker restart.
    """
    return is_interrupted_stop(job_data) and job_data["recovery"].get("cause") == WORKER_RESTART_CAUSE


def _restarts_from_beginning(job_store: Any, job_data: dict) -> bool:
    """Return whether an interrupted run with no checkpoint can start again from the beginning.

    Args:
        job_store: The job store used to test for a saved checkpoint.
        job_data: Raw job row from the store.

    Returns:
        ``True`` for an interrupted run that has no checkpoint.
    """
    if not is_interrupted_stop(job_data):
        return False
    has_checkpoint = getattr(job_store, "has_gepa_checkpoint", None)
    return callable(has_checkpoint) and not has_checkpoint(job_data["optimization_id"])


def has_retired_target(job_data: dict) -> bool:
    """Return whether a stored run names a text or agent target.

    Every run optimizes a repository (SKY-834). A stored text or agent run stays
    in history, but it never runs again. Judge sessions are not black-box runs,
    so the rule skips them.

    Args:
        job_data: Raw job row from the store.

    Returns:
        ``True`` when the stored payload names a target other than a repository.
    """
    payload = job_data.get("payload")
    optimization_type = (parse_overview(job_data) or {}).get(
        PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE, OPTIMIZATION_TYPE_BLACKBOX
    )
    if not isinstance(payload, dict) or "judge" in payload or optimization_type != OPTIMIZATION_TYPE_BLACKBOX:
        return False
    # A payload with no target is a text run, because the target kind defaults to text.
    return not is_repo_payload(payload)


def _resume_candidate_id(job_data: dict) -> str | None:
    """Apply the cheap (no-query) resume gates and return the job id when they pass.

    Shared by :func:`is_resumable` (per-row) and :func:`resumable_id_flags`
    (batched) so both paths gate identically before the checkpoint lookup.

    Args:
        job_data: Raw job row from the store.

    Returns:
        The optimization id when the row is a resume candidate, else ``None``.
    """
    status = status_to_job_status(job_data.get("status", "pending"))
    budget_stop = is_budget_stop(status, job_data)
    resumable_status = status in {OptimizationStatus.failed, OptimizationStatus.cancelled, OptimizationStatus.paused}
    if not resumable_status and not budget_stop:
        return None
    # A manual pause or a budget stop is user-driven, and a worker restart is not
    # the run's fault, so each is exempt from the attempt cap; only other
    # failed/cancelled runs are bounded by it.
    cap_exempt = status == OptimizationStatus.paused or budget_stop or is_worker_restart_stop(job_data)
    if not cap_exempt and int(job_data.get("attempts") or 0) >= settings.job_max_attempts:
        return None
    return job_data.get("optimization_id") or None


def is_budget_stop(status: OptimizationStatus, job_data: dict) -> bool:
    """Return whether the run halted at its spending limit with its work intact.

    Args:
        status: Parsed status of the row.
        job_data: Raw job row from the store.

    Returns:
        ``True`` for a ``stopped`` row whose stop reason is the budget limit,
        which raising the limit lets continue from its checkpoint.
    """
    return status == OptimizationStatus.stopped and job_data.get("stop_reason") == "budget_reached"


def _retired_list_ids(job_store: Any, rows: list[dict]) -> set[str]:
    """Return the ids of rows that name a text or agent target.

    List and detail rows load without the payload, so :func:`has_retired_target` cannot judge them alone (SKY-834).
    One query reads only the ``target`` and ``judge`` members of the payloads that the rows do not hold.

    Args:
        job_store: The job store that holds the payloads.
        rows: Raw job rows from a list query.

    Returns:
        The ids whose stored payload names a target other than a repository.
    """
    missing = [row["optimization_id"] for row in rows if row.get("payload") is None]
    targets = job_store.payload_targets(missing) if missing else {}
    return {
        row["optimization_id"]
        for row in rows
        if has_retired_target(
            row if row.get("payload") is not None else {**row, "payload": targets.get(row["optimization_id"])}
        )
    }


def resumable_id_flags(job_store: Any, rows: list[dict]) -> set[str]:
    """Return the ids in ``rows`` whose runs can offer Resume, in batches.

    The batched counterpart of :func:`is_resumable` for list pages. The cheap
    gates run in Python. Then one query reads the target of the candidates
    that came without a payload, and the checkpoint check covers all
    candidates together. Stores without the checkpoint batch method fall
    back to the per-row probe with identical results.

    Args:
        job_store: The job store used to read targets and test for saved checkpoints.
        rows: Raw job rows from the store.

    Returns:
        The set of resumable optimization ids.
    """
    passing = [row for row in rows if _resume_candidate_id(row)]
    retired = _retired_list_ids(job_store, passing)
    candidates = [row["optimization_id"] for row in passing if row["optimization_id"] not in retired]
    if not candidates:
        return set()
    restarts = {
        row["optimization_id"]
        for row in rows
        if row.get("optimization_id") in candidates and _restarts_from_beginning(job_store, row)
    }
    batch = getattr(job_store, "resumable_state_ids", None)
    if callable(batch):
        return set(batch(candidates)) | restarts
    return {oid for oid in candidates if _has_resumable_state(job_store, oid)} | restarts


def is_pausable(job_store: Any, job_data: dict) -> bool:
    """Return whether a running optimization can be manually paused.

    True only while the run is actively ``running`` and already has
    saved optimizer state, so a pause is guaranteed to be resumable — pausing
    before the first checkpoint would otherwise strand the run. The checkpoint
    lookup is gated behind the status/type checks so it runs for the single
    candidate row only.

    Args:
        job_store: The job store used to test for a saved checkpoint.
        job_data: Raw job row from the store.

    Returns:
        ``True`` when the run should offer a Pause control.
    """
    optimization_id = _pause_candidate_id(job_data)
    if not optimization_id:
        return False
    return _has_resumable_state(job_store, optimization_id)


def _pause_candidate_id(job_data: dict) -> str | None:
    """Apply the cheap pause gates and return the job id when they pass.

    Args:
        job_data: Raw job row from the store.

    Returns:
        The optimization id for a running row, else ``None``.
    """
    status = status_to_job_status(job_data.get("status", "pending"))
    if status != OptimizationStatus.running:
        return None
    return job_data.get("optimization_id") or None


def pausable_id_flags(job_store: Any, rows: list[dict]) -> set[str]:
    """Return the ids in ``rows`` that can offer Pause, in one batch.

    Args:
        job_store: The job store used to test for saved checkpoints.
        rows: Raw job rows from the store.

    Returns:
        The set of pausable optimization ids.
    """
    candidates = [oid for row in rows if (oid := _pause_candidate_id(row))]
    if not candidates:
        return set()
    batch = getattr(job_store, "resumable_state_ids", None)
    if callable(batch):
        return set(batch(candidates))
    return {oid for oid in candidates if _has_resumable_state(job_store, oid)}


def _has_resumable_state(job_store: Any, optimization_id: str) -> bool:
    """Return whether a saved GEPA checkpoint exists to resume from.

    Args:
        job_store: The job store to query.
        optimization_id: The job id to test.

    Returns:
        ``True`` when there is state to resume from.
    """
    compatible = getattr(job_store, "has_compatible_gepa_checkpoint", None)
    if callable(compatible):
        return bool(compatible(optimization_id))
    has_checkpoint = getattr(job_store, "has_gepa_checkpoint", None)
    return bool(callable(has_checkpoint) and has_checkpoint(optimization_id))


def build_summary(job_data: dict) -> OptimizationSummaryResponse:
    """Build a compact dashboard-card summary from a raw job dict.

    Args:
        job_data: Raw job row from the job store.

    Returns:
        A populated :class:`OptimizationSummaryResponse` for dashboard rendering.
    """
    created_at = parse_timestamp(job_data.get("created_at")) or datetime.now(UTC)
    started_at = parse_timestamp(job_data.get("started_at"))
    completed_at = parse_timestamp(job_data.get("completed_at"))
    overview = parse_overview(job_data)
    job_status = status_to_job_status(job_data.get("status", "pending"))

    result_data = job_data.get("result")
    latest_metrics = job_data.get("latest_metrics", {})
    baseline = None
    optimized = None
    if isinstance(result_data, dict):
        baseline, optimized = result_scores(result_data)

    metric_improvement = None
    if baseline is not None and optimized is not None:
        # Positive when the run got better, also when a lower score is better (SKY-750).
        gain = baseline - optimized if result_data.get("direction") == MINIMIZE else optimized - baseline
        metric_improvement = round(gain, 6)

    elapsed_str, elapsed_secs = compute_elapsed(
        created_at, started_at, completed_at, job_data.get("accumulated_runtime_seconds") or 0.0
    )

    return OptimizationSummaryResponse(
        optimization_id=job_data["optimization_id"],
        status=job_status,
        message=job_data.get("message"),
        created_at=created_at,
        started_at=started_at,
        completed_at=completed_at,
        elapsed=elapsed_str,
        elapsed_seconds=elapsed_secs,
        **overview_to_base_fields(overview),
        seed=overview.get(PAYLOAD_OVERVIEW_SEED),
        latest_metrics=latest_metrics,
        progress_count=job_data.get("progress_count", 0),
        log_count=job_data.get("log_count", 0),
        stored_bytes=job_data.get("stored_bytes", 0),
        baseline_test_metric=baseline,
        optimized_test_metric=optimized,
        metric_improvement=metric_improvement,
        summary_text=job_data.get("summary_text"),
    )
