"""Meter a local run's shares of the CLI plans' weekly limits.

A This Mac run can take a share of a Codex or Claude plan's weekly limit,
for example 5 % of the plan's 7-day window or of one model's weekly limit.
The plan reports only the account's total used percent, which other
sessions on the same plan raise too. So the meter learns how many percent
points one of the run's tokens costs. The plan shows whole percents, so the
meter measures only from one change of the reading (a tick) to the next:

    rate = (used percent at this tick - used percent at the last tick) / run tokens between the ticks

and keeps the lowest rate it sees. Other sessions can only raise the
observed rate, so the lowest one is the closest to the run's own cost. The
run's draw is its tokens times that rate. A weekly reset (the used percent
drops, or the reset time moves on) starts a new baseline and keeps the rate.

When a pre-run calibration (:mod:`core.local.plan_calibration`) saved a rate
for the share's CLI and limit, the share starts with that rate, so its draw
counts from the first token. The meter then uses the lower of the seeded and
the learned rate.

A rate saved with the ``kinds`` method (SKY-1140, fit token-kind ratios) is a
model scale per output-equivalent token. The share then counts each call's
tokens weighted by the CLI's kind ratios (input, cache read, cache write and
output; output is 1). A call without a usage body counts its raw tokens,
which is never fewer, so the share stops early, never late. A rate saved
before SKY-1140 counts every token the same.

The state lives in ``<local_state_dir>/plan_shares.json``, keyed by the
execution budget id, so the worker that meters and the API that shows the
run read the same numbers. The arithmetic functions take readings and token
counts as arguments and touch no file.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from ..config import Settings
from .calibration_state import seeded_calibration
from .cli_catalog import CLI_MODELS, CliProvider
from .cli_quota import read_cli_quotas

logger = logging.getLogger(__name__)

PLAN_SHARES_FILENAME = "plan_shares.json"
WEEKLY_LIMIT = "weekly"
MODEL_LIMIT_PREFIX = "model:"
_WEEKLY_WINDOW = "7d"
# Claude and Codex report a reset time that can move by seconds between
# reads; only a move of this much or more is a new week.
_RESET_MOVE = timedelta(hours=1)
# This Mac runs only a few runs at a time, so the oldest of this many runs
# has ended long before a new run drops it.
KEPT_RUNS = 50

# The token kinds a plan prices apart. Thinking tokens are billed as output.
KINDS = ("input", "cache_read", "cache_write", "output")

_lock = threading.Lock()

QuotaReader = Callable[[Settings], Mapping[str, Mapping[str, Any]]]


def limit_reading(quota: Mapping[str, Any] | None, limit: str) -> dict[str, Any] | None:
    """Find one limit's reading in a CLI's quota document.

    Args:
        quota: One CLI's quota from :func:`read_cli_quotas`, or ``None``.
        limit: ``weekly`` or ``model:<display name>``; the name match ignores case.

    Returns:
        ``{used_percent, resets_at}``, or ``None`` when the quota is not ``ok``
        or has no such limit.
    """
    if not quota or quota.get("status") != "ok":
        return None
    if limit == WEEKLY_LIMIT:
        entries = [item for item in quota.get("windows") or [] if item.get("window") == _WEEKLY_WINDOW]
    elif limit.startswith(MODEL_LIMIT_PREFIX):
        name = limit[len(MODEL_LIMIT_PREFIX) :].strip().lower()
        entries = [item for item in quota.get("models") or [] if str(item.get("name", "")).strip().lower() == name]
    else:
        return None
    for item in entries:
        used = item.get("used_percent")
        if isinstance(used, int | float) and not isinstance(used, bool):
            return {"used_percent": float(used), "resets_at": item.get("resets_at")}
    return None


def share_above_remainder(
    shares: Sequence[Mapping[str, Any]], quotas: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    """Find the first share that asks for more than its limit has left now.

    A share whose limit has no reading (the quota read is not ``ok``) is not
    refused: the user cannot see the remainder either.

    Args:
        shares: ``{cli, limit, percent}`` entries.
        quotas: ``{cli: quota}`` from :func:`read_cli_quotas`.

    Returns:
        ``{cli, limit, remaining_percent}`` of the refused share, or ``None``.
    """
    for share in shares:
        reading = limit_reading(quotas.get(share["cli"]), share["limit"])
        if reading is None:
            continue
        remaining = max(0.0, 100.0 - reading["used_percent"])
        if float(share["percent"]) > remaining:
            return {"cli": share["cli"], "limit": share["limit"], "remaining_percent": round(remaining, 1)}
    return None


def share_limit_missing(
    shares: Sequence[Mapping[str, Any]], quotas: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    """Find the first share whose plan reads ``ok`` but shows no such limit.

    The meter could never read that limit, so the share would never stop the
    run. A plan that is unreadable as a whole is not named here.

    Args:
        shares: ``{cli, limit, percent}`` entries.
        quotas: ``{cli: quota}`` from :func:`read_cli_quotas`.

    Returns:
        ``{cli, limit}`` of that share, or ``None``.
    """
    for share in shares:
        quota = quotas.get(share["cli"])
        if quota and quota.get("status") == "ok" and limit_reading(quota, share["limit"]) is None:
            return {"cli": share["cli"], "limit": share["limit"]}
    return None


def _count(usage: Mapping[str, Any], key: str) -> int:
    """Read one token count from a usage body.

    Args:
        usage: A CLI call's usage body.
        key: The field name.

    Returns:
        The count, or 0 when it is missing or not a number.
    """
    value = usage.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(0, int(value))


def usage_kinds(usage: Mapping[str, Any]) -> dict[str, int]:
    """Split a CLI call's usage body into the token kinds.

    Args:
        usage: The call's usage body; ``prompt_tokens`` includes the cache
            reads and writes.

    Returns:
        ``{input, cache_read, cache_write, output}`` token counts.
    """
    cache_read = _count(usage, "cache_read_tokens")
    cache_write = _count(usage, "cache_write_5m_tokens") + _count(usage, "cache_write_1h_tokens")
    return {
        "input": max(0, _count(usage, "prompt_tokens") - cache_read - cache_write),
        "cache_read": cache_read,
        "cache_write": cache_write,
        "output": _count(usage, "completion_tokens"),
    }


def weighted_tokens(ratios: Mapping[str, float], usage: Mapping[str, Any]) -> float:
    """Count a call's tokens in output-equivalent tokens.

    Args:
        ratios: The CLI's kind ratios; a missing kind weighs 1, like output.
        usage: The call's usage body.

    Returns:
        The sum of each kind's tokens times its ratio.
    """
    kinds = usage_kinds(usage)
    return sum(float(ratios.get(kind, 1.0)) * kinds[kind] for kind in KINDS)


def new_share(
    share: Mapping[str, Any],
    reading: Mapping[str, Any] | None,
    seeded: float | None = None,
    ratios: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Build one share's meter state at run start.

    Args:
        share: ``{cli, limit, percent}``.
        reading: The limit's reading at run start, or ``None`` when it is
            unavailable; the first later reading is the baseline then.
        seeded: The calibrated rate in percent points per token, or ``None``.
        ratios: The CLI's kind ratios when the rate uses the ``kinds``
            method; then ``tokens`` counts output-equivalent tokens.

    Returns:
        The share's state.
    """
    state: dict[str, Any] = {
        "cli": share["cli"],
        "limit": share["limit"],
        "percent": float(share["percent"]),
        "tokens": 0,
        "base_used": None,
        "base_tokens": 0,
        "base_resets_at": None,
        "last_used": None,
        "tick_used": None,
        "tick_tokens": None,
        "past_rise": 0.0,
        "min_rate": None,
        "seeded_rate": seeded,
        "kind_ratios": dict(ratios) if ratios else None,
        "stopped": False,
    }
    observe(state, reading)
    return state


def _normalized(text: str) -> str:
    """Keep only the lowercase letters and digits of a model name.

    Args:
        text: A model slug or a limit's display name.

    Returns:
        The normalized text, so ``GPT-5.3-Codex-Spark`` matches ``openai/gpt-5.3-codex-spark``.
    """
    return re.sub(r"[^a-z0-9]", "", text.lower())


def call_counts(state: Mapping[str, Any], cli: str, model: str | None) -> bool:
    """Tell whether one CLI call's tokens count against a share.

    Args:
        state: The share's state.
        cli: The CLI that served the call.
        model: The call's model slug, or ``None`` for the CLI's default model.

    Returns:
        ``True`` for the share's CLI, and for a model limit only when the
        limit's name is in the call's model.
    """
    if state["cli"] != cli:
        return False
    limit = str(state["limit"])
    if not limit.startswith(MODEL_LIMIT_PREFIX):
        return True
    name = _normalized(limit[len(MODEL_LIMIT_PREFIX) :])
    return bool(name) and model is not None and name in _normalized(model)


def _parse_time(value: Any) -> datetime | None:
    """Read an ISO time, or give ``None``.

    Args:
        value: An ISO string.

    Returns:
        The aware time, or ``None`` for a missing, bad or naive value.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _new_week(state: Mapping[str, Any], used: float, resets_at: Any) -> bool:
    """Tell whether a reading belongs to a later weekly window than the baseline.

    Args:
        state: The share's state with a baseline.
        used: The reading's used percent.
        resets_at: The reading's reset time.

    Returns:
        ``True`` when the used percent dropped or the reset time moved on.
    """
    if state["last_used"] is not None and used < state["last_used"]:
        return True
    old, new = _parse_time(state["base_resets_at"]), _parse_time(resets_at)
    return old is not None and new is not None and new - old >= _RESET_MOVE


def observe(state: dict[str, Any], reading: Mapping[str, Any] | None) -> None:
    """Fold one limit reading into a share's state, in place.

    Args:
        state: The share's state; ``tokens`` must already count every call
            that the reading can include.
        reading: ``{used_percent, resets_at}``, or ``None`` to do nothing.
    """
    if reading is None:
        return
    used = float(reading["used_percent"])
    resets_at = reading.get("resets_at")
    if state["base_used"] is not None and _new_week(state, used, resets_at):
        state["past_rise"] += max(0.0, state["last_used"] - state["base_used"])
        state["base_used"] = None
    if state["base_used"] is None:
        state.update(
            base_used=used,
            base_tokens=state["tokens"],
            base_resets_at=resets_at,
            last_used=used,
            tick_used=None,
            tick_tokens=None,
        )
        return
    # Readings are whole percents. A reading that changes shows that the true
    # value just crossed it, so only the span between two changes is a known
    # rise. The baseline's place inside its percent is unknown, so the span up
    # to the first change gives no rate.
    if used > state["last_used"]:
        tick_used, tick_tokens = state.get("tick_used"), state.get("tick_tokens")
        if tick_used is not None and state["tokens"] > tick_tokens:
            rate = (used - tick_used) / (state["tokens"] - tick_tokens)
            state["min_rate"] = rate if state["min_rate"] is None else min(state["min_rate"], rate)
        state.update(tick_used=used, tick_tokens=state["tokens"])
    state["last_used"] = used


def effective_rate(state: Mapping[str, Any]) -> float | None:
    """Return the rate the meter uses: the lower of the seeded and the learned rate.

    Args:
        state: The share's state; a state stored before calibration has no seed.

    Returns:
        Percent points per token, or ``None`` with neither rate.
    """
    rates = [rate for rate in (state.get("seeded_rate"), state["min_rate"]) if rate is not None]
    return min(rates) if rates else None


def draw_percent(state: Mapping[str, Any]) -> float:
    """Estimate a share's draw on its limit so far.

    Args:
        state: The share's state.

    Returns:
        The run's tokens times the effective rate, in percent points; 0
        without a seeded rate before the reading changes twice.
    """
    rate = effective_rate(state)
    return 0.0 if rate is None else state["tokens"] * rate


def real_rise(state: Mapping[str, Any]) -> float:
    """Return how much the plan's limit rose since run start, from every session.

    Args:
        state: The share's state.

    Returns:
        The rise in percent points, across weekly resets.
    """
    if state["base_used"] is None:
        return state["past_rise"]
    return state["past_rise"] + max(0.0, state["last_used"] - state["base_used"])


def share_view(state: Mapping[str, Any]) -> dict[str, Any]:
    """Build the run detail entry of one share.

    Args:
        state: The share's state.

    Returns:
        ``{cli, limit, percent, used_percent, stopped}``.
    """
    return {
        "cli": state["cli"],
        "limit": state["limit"],
        "percent": state["percent"],
        "used_percent": round(min(draw_percent(state), 100.0), 1),
        "stopped": bool(state["stopped"]),
    }


def _path(settings: Settings) -> Path | None:
    """Return the state file path, or ``None`` without a state directory.

    Args:
        settings: Settings with ``local_state_dir``.

    Returns:
        ``<local_state_dir>/plan_shares.json``, or ``None``.
    """
    if not settings.local_state_dir:
        return None
    return Path(settings.local_state_dir) / PLAN_SHARES_FILENAME


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold the state file's lock, across threads and processes.

    Args:
        path: The state file path.

    Yields:
        Nothing; the lock is held while the block runs.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, path.with_suffix(".lock").open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(path: Path) -> dict[str, Any]:
    """Read every run's state from the file.

    Args:
        path: The state file path.

    Returns:
        ``{budget_id: run state}``; a missing or bad file gives ``{}``.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write(path: Path, runs: Mapping[str, Any]) -> None:
    """Replace the state file atomically, so a reader never sees half of it.

    Args:
        path: The state file path.
        runs: ``{budget_id: run state}``.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".plan_shares.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(runs, handle, indent=2, sort_keys=True)
        Path(tmp_name).replace(path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def read_run(settings: Settings, budget_id: str) -> dict[str, Any] | None:
    """Read one run's plan-share state.

    Args:
        settings: Settings with ``local_state_dir``.
        budget_id: The run's execution budget id.

    Returns:
        ``{shares, stopped_share, logged}``, or ``None`` for a run with no shares.
    """
    path = _path(settings)
    if path is None:
        return None
    run = _read(path).get(budget_id)
    return run if isinstance(run, dict) and run.get("shares") else None


def register_run(
    settings: Settings,
    budget_id: str,
    shares: Sequence[Mapping[str, Any]],
    quotas: Mapping[str, Mapping[str, Any]],
    models: Sequence[tuple[str, str]] = (),
) -> None:
    """Store a run's shares with their start readings and calibrated rates.

    A retry of the same budget keeps the stored state, so its meter does not
    start again. Only the newest ``KEPT_RUNS`` runs stay in the file.

    Args:
        settings: Settings with ``local_state_dir``.
        budget_id: The run's execution budget id.
        shares: ``{cli, limit, percent}`` entries; empty stores nothing.
        quotas: The quotas read at submit, the run's start readings.
        models: The run's ``(cli, model id)`` pairs, which pick the seeded rate.

    Raises:
        ValueError: When ``local_state_dir`` is unset.
    """
    if not shares:
        return
    path = _path(settings)
    if path is None:
        raise ValueError("local_state_dir is not set")
    with _locked(path):
        runs = _read(path)
        if budget_id in runs:
            return
        stored = []
        for share in shares:
            found = seeded_calibration(
                settings, share["cli"], share["limit"], [model for cli, model in models if cli == share["cli"]]
            )
            seeded, ratios = found if found is not None else (None, None)
            stored.append(new_share(share, limit_reading(quotas.get(share["cli"]), share["limit"]), seeded, ratios))
        runs[budget_id] = {
            "shares": stored,
            "stopped_share": None,
            "logged": False,
            "started_at": datetime.now(UTC).isoformat(),
        }
        # The file is read and rewritten on each CLI call, so it keeps only
        # the newest runs. An ended run's page still shows its bars, so a run
        # is not dropped when it ends.
        kept = sorted(
            runs, key=lambda key: str(runs[key].get("started_at") or "") if isinstance(runs[key], dict) else ""
        )
        _write(path, {key: runs[key] for key in kept[-KEPT_RUNS:]})


def summary_line(budget_id: str, run: Mapping[str, Any]) -> str:
    """Build the one log line that compares each share's estimate with the plan.

    Args:
        budget_id: The run's execution budget id.
        run: The run's state.

    Returns:
        The line, with each share's estimated draw and the plan's real rise.
    """
    parts = [
        f"{state['cli']} {state['limit']} share {state['percent']:g}%: estimated draw "
        f"{draw_percent(state):.2f}%, plan rise {real_rise(state):.2f}%, tokens {state['tokens']:.0f}"
        + (" (stopped the run)" if state["stopped"] else "")
        for state in run["shares"]
    ]
    return f"Plan shares of budget {budget_id}: " + "; ".join(parts)


def log_run_end(settings: Settings, budget_id: str) -> None:
    """Log a run's summary line once, when the run ends without a share stop.

    Args:
        settings: Settings with ``local_state_dir``.
        budget_id: The run's execution budget id.
    """
    path = _path(settings)
    if path is None or read_run(settings, budget_id) is None:
        return
    with _locked(path):
        runs = _read(path)
        run = runs.get(budget_id)
        if not isinstance(run, dict) or run.get("logged"):
            return
        run["logged"] = True
        _write(path, runs)
    logger.info(summary_line(budget_id, run))


def meter_call(
    settings: Settings,
    budget_id: str,
    *,
    cli: str,
    model: str | None,
    tokens: int,
    usage: Mapping[str, Any] | None = None,
    read_quotas: QuotaReader = read_cli_quotas,
) -> str | None:
    """Count one CLI call against a run's shares and tell whether a share is reached.

    The quota read is cached for 30 seconds, so most calls only add tokens.

    Args:
        settings: Settings with ``local_state_dir``.
        budget_id: The run's execution budget id.
        cli: The CLI that served the call.
        model: The call's model slug, or ``None`` for the CLI's default.
        tokens: The call's prompt and completion tokens.
        usage: The call's usage body, which a share with kind ratios weighs
            by kind; ``None`` counts ``tokens`` as they are.
        read_quotas: Reads ``{cli: quota}``; a seam for tests.

    Returns:
        The stop message when this call made a share reach its percent, else ``None``.
    """
    path = _path(settings)
    if path is None or tokens <= 0:
        return None
    run = read_run(settings, budget_id)
    if run is None or run.get("stopped_share") is not None:
        return None
    # The calibrator measures the CLI's default as the catalog's first model,
    # so a call without a model counts against that model's limit too.
    model = model or next(iter(CLI_MODELS.get(cast(CliProvider, cli), {})), None)
    if not any(call_counts(state, cli, model) for state in run["shares"]):
        return None
    with _locked(path):
        runs = _read(path)
        run = runs.get(budget_id)
        if not isinstance(run, dict):
            return None
        for state in run["shares"]:
            if call_counts(state, cli, model):
                ratios = state.get("kind_ratios")
                state["tokens"] += weighted_tokens(ratios, usage) if ratios and usage else int(tokens)
        _write(path, runs)
    # The read can take seconds, so it runs outside the lock.
    quotas = read_quotas(settings)
    with _locked(path):
        runs = _read(path)
        run = runs.get(budget_id)
        if not isinstance(run, dict) or run.get("stopped_share") is not None:
            return None
        for state in run["shares"]:
            if state["cli"] == cli:
                observe(state, limit_reading(quotas.get(cli), state["limit"]))
        reached = next(
            (index for index, state in enumerate(run["shares"]) if draw_percent(state) >= state["percent"]), None
        )
        if reached is not None:
            run["shares"][reached]["stopped"] = True
            run["stopped_share"] = reached
            run["logged"] = True
        _write(path, runs)
    if reached is None:
        return None
    logger.info(summary_line(budget_id, run))
    share = run["shares"][reached]
    return f"The run used its {share['percent']:g}% share of the {share['cli']} {share['limit']} limit."


def enforce_call(
    runtime: Any,
    settings: Settings,
    *,
    cli: str,
    model: str | None,
    tokens: int,
    usage: Mapping[str, Any] | None = None,
) -> None:
    """Meter one CLI call and stop the whole run when a plan share is reached.

    The stop goes through the money budget's stop path, so the run ends and
    keeps its best result. A meter failure is logged and never fails the call.

    Args:
        runtime: The run's ``BudgetRuntime``.
        settings: Settings with ``local_state_dir``.
        cli: The CLI that served the call.
        model: The call's model slug, or ``None`` for the CLI's default.
        tokens: The call's prompt and completion tokens.
        usage: The call's usage body, for a share with kind ratios.
    """
    try:
        message = meter_call(settings, str(runtime.budget_id), cli=cli, model=model, tokens=tokens, usage=usage)
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Plan share: could not meter a %s call", cli, exc_info=True)
        return
    if message is None:
        return
    # ``meter_call`` already recorded the stop and never reports it again, so a
    # failed admission stop must still trip the latch (SKY-1108).
    try:
        runtime.service.stop_admission(runtime.budget_id, runtime.username, reason="budget_reached")
    finally:
        runtime.stop.trip(message)
