"""Tests for the plan-share meter: the draw arithmetic, the state file and the run stop."""

from __future__ import annotations

import functools
from typing import Any

import pytest

from ...billing.signals import BudgetReached, BudgetStopLatch
from ...config import Settings
from .. import calibration_state, plan_share
from ..cli_catalog import CLI_MODELS
from ..plan_share import (
    call_counts,
    draw_percent,
    enforce_call,
    limit_reading,
    meter_call,
    new_share,
    observe,
    read_run,
    real_rise,
    register_run,
    share_above_remainder,
    share_limit_missing,
    share_view,
)

_WEEK = "2026-12-01T00:00:00+00:00"
_NEXT_WEEK = "2026-12-08T00:00:00+00:00"


def _reading(used: float, resets_at: str = _WEEK) -> dict[str, Any]:
    """Build one limit reading.

    Args:
        used: The used percent.
        resets_at: The reset time.

    Returns:
        ``{used_percent, resets_at}``.
    """
    return {"used_percent": used, "resets_at": resets_at}


def _quota(weekly: float | None, models: dict[str, float] | None = None, status: str = "ok") -> dict[str, Any]:
    """Build one CLI's quota document.

    Args:
        weekly: The 7-day window's used percent, or ``None`` for no window.
        models: ``{name: used percent}`` model limits.
        status: The read's status.

    Returns:
        The quota document in :func:`read_cli_quotas` shape.
    """
    windows = [{"window": "5h", "used_percent": 1.0, "resets_at": None}]
    if weekly is not None:
        windows.append({"window": "7d", "used_percent": weekly, "resets_at": _WEEK})
    return {
        "status": status,
        "windows": windows,
        "models": [{"name": name, "used_percent": used, "resets_at": _WEEK} for name, used in (models or {}).items()],
    }


def _share(cli: str = "codex", limit: str = "weekly", percent: float = 5.0) -> dict[str, Any]:
    """Build one requested share.

    Args:
        cli: The CLI.
        limit: ``weekly`` or ``model:<name>``.
        percent: The share.

    Returns:
        ``{cli, limit, percent}``.
    """
    return {"cli": cli, "limit": limit, "percent": percent}


def test_limit_reading_finds_the_weekly_window_and_a_model_limit() -> None:
    """The weekly limit is the 7d window; a model limit matches its name in any case."""
    quota = _quota(40.0, {"Sonnet": 12.0})

    assert limit_reading(quota, "weekly") == {"used_percent": 40.0, "resets_at": _WEEK}
    assert limit_reading(quota, "model:sonnet")["used_percent"] == 12.0
    assert limit_reading(quota, "model:Opus") is None
    assert limit_reading(_quota(40.0, status="unavailable"), "weekly") is None


def test_first_change_sets_no_rate() -> None:
    """The span from the baseline to the first change has an unknown rise, so it gives no rate."""
    state = new_share(_share(), _reading(40.0))
    state["tokens"] = 1000
    observe(state, _reading(42.0))

    assert state["min_rate"] is None
    assert draw_percent(state) == 0.0
    assert real_rise(state) == pytest.approx(2.0)


def test_lowest_rate_removes_a_noisy_second_session() -> None:
    """A burst from another session raises the observed rate; the lowest rate keeps the run's own cost."""
    state = new_share(_share(), _reading(40.0))
    state["tokens"] = 1000
    observe(state, _reading(41.0))
    state["tokens"] = 2000
    observe(state, _reading(42.0))
    state["tokens"] = 3000
    # Another session on the plan adds 4 points.
    observe(state, _reading(47.0))

    assert state["min_rate"] == pytest.approx(0.001)
    assert draw_percent(state) == pytest.approx(3.0)
    assert real_rise(state) == pytest.approx(7.0)


def test_zero_rise_sets_no_rate() -> None:
    """A rise below the reading's resolution leaves the draw at zero, not a zero rate forever."""
    state = new_share(_share(), _reading(40.0))
    state["tokens"] = 500
    observe(state, _reading(40.0))
    state["tokens"] = 1000
    observe(state, _reading(41.0))
    assert state["min_rate"] is None
    state["tokens"] = 2000
    observe(state, _reading(42.0))

    assert draw_percent(state) == pytest.approx(2.0)


def test_model_limit_counts_only_matching_calls() -> None:
    """A model limit counts tokens only of calls whose model has the limit's name."""
    state = new_share(_share("claude", "model:Sonnet"), _reading(10.0))

    assert call_counts(state, "claude", "anthropic/claude-sonnet-4.6") is True
    assert call_counts(state, "claude", "anthropic/claude-opus-4.6") is False
    assert call_counts(state, "claude", None) is False
    assert call_counts(state, "codex", "anthropic/claude-sonnet-4.6") is False
    codex = new_share(_share("codex", "model:GPT-5.3-Codex-Spark"), _reading(0.0))
    assert call_counts(codex, "codex", "openai/gpt-5.3-codex-spark") is True
    assert call_counts(new_share(_share("claude"), None), "claude", None) is True


def test_weekly_reset_restarts_the_baseline_and_keeps_the_rate() -> None:
    """After a reset the meter takes a new baseline; the rate it learned stays."""
    state = new_share(_share(), _reading(90.0))
    state["tokens"] = 1000
    observe(state, _reading(91.0))
    state["tokens"] = 1500
    observe(state, _reading(92.0))
    state["tokens"] = 2000
    observe(state, _reading(1.0, _NEXT_WEEK))

    assert state["base_used"] == 1.0
    assert state["base_tokens"] == 2000
    assert state["min_rate"] == pytest.approx(0.002)
    assert draw_percent(state) == pytest.approx(4.0)
    assert real_rise(state) == pytest.approx(2.0)
    # The first change of the new week is a first tick again, not a span from week one's last tick.
    state["tokens"] = 2500
    observe(state, _reading(2.0, _NEXT_WEEK))
    assert state["min_rate"] == pytest.approx(0.002)
    assert real_rise(state) == pytest.approx(3.0)


def test_reset_time_move_alone_is_a_new_week() -> None:
    """A later reset time starts a new baseline even when the used percent did not drop."""
    state = new_share(_share(), _reading(5.0))
    state["tokens"] = 100
    observe(state, _reading(6.0, _NEXT_WEEK))

    assert state["base_used"] == 6.0
    assert state["min_rate"] is None


def test_unavailable_start_reading_takes_the_first_later_baseline() -> None:
    """Without a start reading the first reading is the baseline, at the tokens counted then."""
    state = new_share(_share(), None)
    state["tokens"] = 300
    observe(state, _reading(10.0))
    state["tokens"] = 1300
    observe(state, _reading(11.0))
    state["tokens"] = 2300
    observe(state, _reading(12.0))

    assert state["min_rate"] == pytest.approx(0.001)
    assert draw_percent(state) == pytest.approx(2.3)


def test_share_above_remainder_refuses_and_skips_unavailable_reads() -> None:
    """A share above the limit's remainder is refused; an unavailable read is not."""
    quotas = {"codex": _quota(97.0), "claude": _quota(None, status="unavailable")}

    assert share_above_remainder([_share("codex", percent=3.0)], quotas) is None
    assert share_above_remainder([_share("codex", percent=4.0)], quotas) == {
        "cli": "codex",
        "limit": "weekly",
        "remaining_percent": 3.0,
    }
    assert share_above_remainder([_share("claude", percent=50.0)], quotas) is None


def test_share_limit_missing_finds_only_a_readable_plan_without_the_limit() -> None:
    """A readable plan without the limit is named; a plan that is unreadable as a whole is not."""
    quotas = {"codex": _quota(40.0, {"Sonnet": 10.0}), "claude": _quota(None, status="unavailable")}

    assert share_limit_missing([_share("codex"), _share("codex", "model:sonnet")], quotas) is None
    assert share_limit_missing([_share("codex", "model:Opus")], quotas) == {"cli": "codex", "limit": "model:Opus"}
    assert share_limit_missing([_share("codex"), _share("claude", "model:Opus")], quotas) is None
    assert share_limit_missing([_share("codex")], {"codex": _quota(None)}) == {"cli": "codex", "limit": "weekly"}
    assert share_limit_missing([_share("codex")], {}) is None


def test_share_view_rounds_the_draw() -> None:
    """The run detail entry shows the draw rounded to 0.1."""
    state = new_share(_share(percent=5.0), _reading(40.0))
    state["tokens"] = 3
    observe(state, _reading(41.0))
    state["tokens"] = 6
    observe(state, _reading(42.0))
    state["tokens"] = 7

    assert share_view(state) == {
        "cli": "codex",
        "limit": "weekly",
        "percent": 5.0,
        "used_percent": 2.3,
        "stopped": False,
    }


def _settings(tmp_path) -> Settings:
    """Build settings with a temporary state directory.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        Settings whose ``local_state_dir`` is ``tmp_path``.
    """
    return Settings().model_copy(update={"local_state_dir": str(tmp_path)})


class _Reader:
    """Serve a list of codex weekly readings, one per quota read."""

    def __init__(self, *weekly: float) -> None:
        """Hold the readings.

        Args:
            *weekly: The used percents, in read order.
        """
        self.weekly = list(weekly)
        self.reads = 0

    def __call__(self, settings: Settings) -> dict[str, Any]:
        """Return the next reading.

        Args:
            settings: Unused.

        Returns:
            ``{cli: quota}``.
        """
        del settings
        self.reads += 1
        return {"codex": _quota(self.weekly.pop(0)), "claude": _quota(None, status="unavailable")}


def test_meter_call_stops_at_the_share(tmp_path) -> None:
    """The call whose draw reaches the share returns the stop message and records the share."""
    settings = _settings(tmp_path)
    register_run(settings, "b1", [_share(percent=2.0)], {"codex": _quota(40.0)})
    reader = _Reader(41.0, 42.0)

    assert meter_call(settings, "b1", cli="codex", model="openai/gpt-5.5", tokens=1000, read_quotas=reader) is None
    message = meter_call(settings, "b1", cli="codex", model="openai/gpt-5.5", tokens=1000, read_quotas=reader)

    assert message == "The run used its 2% share of the codex weekly limit."
    run = read_run(settings, "b1")
    assert run["stopped_share"] == 0
    assert run["shares"][0]["stopped"] is True
    assert share_view(run["shares"][0])["used_percent"] == 2.0
    # A stopped run counts nothing more.
    assert meter_call(settings, "b1", cli="codex", model=None, tokens=10, read_quotas=reader) is None


def test_meter_call_marks_only_the_share_that_stopped_the_run(tmp_path) -> None:
    """The share that reached its percent is stopped; the other share is not."""
    settings = _settings(tmp_path)
    register_run(settings, "b1", [_share("claude", percent=50.0), _share(percent=2.0)], {"codex": _quota(40.0)})

    reader = _Reader(41.0, 42.0)
    assert meter_call(settings, "b1", cli="codex", model=None, tokens=1000, read_quotas=reader) is None
    message = meter_call(settings, "b1", cli="codex", model=None, tokens=1000, read_quotas=reader)

    assert message is not None
    views = [share_view(state) for state in read_run(settings, "b1")["shares"]]
    assert [view["stopped"] for view in views] == [False, True]
    assert read_run(settings, "b1")["stopped_share"] == 1


def test_meter_call_skips_other_clis_and_runs_without_shares(tmp_path) -> None:
    """A call on a CLI with no share, or a run with no shares, reads no quota."""
    settings = _settings(tmp_path)
    register_run(settings, "b1", [_share("codex")], {"codex": _quota(40.0)})
    register_run(settings, "b2", [], {})
    reader = _Reader()

    assert meter_call(settings, "b1", cli="claude", model=None, tokens=500, read_quotas=reader) is None
    assert meter_call(settings, "b2", cli="codex", model=None, tokens=500, read_quotas=reader) is None
    assert reader.reads == 0
    assert read_run(settings, "b2") is None
    assert read_run(settings, "b1")["shares"][0]["tokens"] == 0


def test_meter_call_counts_the_default_model_against_its_model_limit(tmp_path) -> None:
    """A call on the CLI's default model (``model=None``) counts against that model's limit, as the calibrator does."""
    settings = _settings(tmp_path)
    name = next(iter(CLI_MODELS["codex"])).split("/")[-1]
    register_run(settings, "b1", [_share(limit=f"model:{name}", percent=50.0)], {"codex": _quota(40.0, {name: 10.0})})

    meter_call(settings, "b1", cli="codex", model=None, tokens=500, read_quotas=lambda _s: {"codex": _quota(40.0)})

    assert read_run(settings, "b1")["shares"][0]["tokens"] == 500


def test_register_run_keeps_the_state_of_a_retry(tmp_path) -> None:
    """A second registration of the same budget does not restart the meter."""
    settings = _settings(tmp_path)
    register_run(settings, "b1", [_share()], {"codex": _quota(40.0)})
    register_run(settings, "b1", [_share()], {"codex": _quota(60.0)})

    assert read_run(settings, "b1")["shares"][0]["base_used"] == 40.0


def test_register_run_keeps_only_the_newest_runs(tmp_path) -> None:
    """A new run drops the oldest stored run past ``KEPT_RUNS``; an ended run stays readable until then."""
    settings = _settings(tmp_path)
    for index in range(plan_share.KEPT_RUNS + 1):
        register_run(settings, f"b{index}", [_share()], {"codex": _quota(40.0)})

    assert read_run(settings, "b0") is None
    assert read_run(settings, "b1") is not None
    assert read_run(settings, f"b{plan_share.KEPT_RUNS}") is not None


class _Service:
    """Record ``stop_admission`` calls."""

    def __init__(self) -> None:
        """Start with no call."""
        self.stops: list[tuple[str, str, str]] = []

    def stop_admission(self, budget_id: str, username: str, *, reason: str) -> None:
        """Record one stop.

        Args:
            budget_id: The budget.
            username: The owner.
            reason: The stop reason.
        """
        self.stops.append((budget_id, username, reason))


class _Runtime:
    """A ``BudgetRuntime`` stand-in with the fields the stop path uses."""

    def __init__(self) -> None:
        """Bind one budget."""
        self.service = _Service()
        self.budget_id = "b1"
        self.username = "alice"
        self.stop = BudgetStopLatch()


def test_enforce_call_trips_the_money_budget_stop(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reached share stops admission and trips the run's stop latch."""
    settings = _settings(tmp_path)
    register_run(settings, "b1", [_share(percent=1.0)], {"codex": _quota(40.0)})
    monkeypatch.setattr(plan_share, "meter_call", functools.partial(meter_call, read_quotas=_Reader(41.0, 42.0)))
    runtime = _Runtime()

    enforce_call(runtime, settings, cli="codex", model=None, tokens=100)
    assert runtime.service.stops == []
    enforce_call(runtime, settings, cli="codex", model=None, tokens=100)

    assert runtime.service.stops == [("b1", "alice", "budget_reached")]
    with pytest.raises(BudgetReached, match="1% share of the codex weekly limit"):
        runtime.stop.check()


class _FailingService(_Service):
    """A budget service whose ``stop_admission`` fails, as on a short database error."""

    def stop_admission(self, budget_id: str, username: str, *, reason: str) -> None:
        """Fail the stop.

        Args:
            budget_id: The budget.
            username: The owner.
            reason: The stop reason.

        Raises:
            RuntimeError: Always.
        """
        del budget_id, username, reason
        raise RuntimeError("database unavailable")


def test_enforce_call_trips_the_latch_when_stop_admission_fails(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed admission stop still trips the latch; ``meter_call`` reports a stop only once (SKY-1108)."""
    settings = _settings(tmp_path)
    register_run(settings, "b1", [_share(percent=1.0)], {"codex": _quota(40.0)})
    monkeypatch.setattr(plan_share, "meter_call", functools.partial(meter_call, read_quotas=_Reader(41.0, 42.0)))
    runtime = _Runtime()
    runtime.service = _FailingService()

    enforce_call(runtime, settings, cli="codex", model=None, tokens=100)
    with pytest.raises(RuntimeError, match="database unavailable"):
        enforce_call(runtime, settings, cli="codex", model=None, tokens=100)

    with pytest.raises(BudgetReached, match="1% share of the codex weekly limit"):
        runtime.stop.check()


def test_equal_readings_with_growing_tokens_do_not_lower_the_rate() -> None:
    """A whole-percent reading that stays the same says nothing new, so the rate stays."""
    state = new_share(_share(), _reading(40.0))
    state["tokens"] = 1000
    observe(state, _reading(41.0))
    state["tokens"] = 2000
    observe(state, _reading(42.0))
    assert state["min_rate"] == pytest.approx(0.001)

    for tokens in (2500, 2900, 2990):
        state["tokens"] = tokens
        observe(state, _reading(42.0))

    assert state["min_rate"] == pytest.approx(0.001)


class _TruePlan:
    """Serve whole-percent readings of a plan that rises only for the run's tokens."""

    def __init__(self, start: float, rate: float) -> None:
        """Hold the plan's true start and the run's true cost.

        Args:
            start: The true used percent at run start.
            rate: The true percent points per token.
        """
        self.start = start
        self.rate = rate
        self.tokens = 0

    def true_used(self) -> float:
        """Return the plan's true used percent now.

        Returns:
            The start plus the run's true draw.
        """
        return self.start + self.tokens * self.rate

    def __call__(self, settings: Settings) -> dict[str, Any]:
        """Return the reading that the plan shows, rounded down to a whole percent.

        Args:
            settings: Unused.

        Returns:
            ``{cli: quota}``.
        """
        del settings
        return {"codex": _quota(float(int(self.true_used())))}


def test_simulated_run_stops_close_to_its_share(tmp_path) -> None:
    """A run metered on whole-percent readings stops within one call of its true share."""
    settings = _settings(tmp_path)
    plan = _TruePlan(start=40.37, rate=0.0001)
    register_run(settings, "b1", [_share(percent=5.0)], {"codex": plan(settings)})

    message = None
    for _ in range(1000):
        plan.tokens += 500
        message = meter_call(settings, "b1", cli="codex", model=None, tokens=500, read_quotas=plan)
        if message is not None:
            break

    assert message is not None
    assert plan.true_used() - plan.start == pytest.approx(5.0, abs=0.1)


def test_enforce_call_without_a_share_does_nothing(tmp_path) -> None:
    """A run with no plan share never stops for a plan."""
    runtime = _Runtime()

    enforce_call(runtime, _settings(tmp_path), cli="codex", model=None, tokens=100)

    assert runtime.service.stops == []
    runtime.stop.check()


_USAGE = {
    "prompt_tokens": 10_100,
    "completion_tokens": 500,
    "total_tokens": 10_600,
    "cache_read_tokens": 9_000,
    "cache_write_5m_tokens": 600,
    "cache_write_1h_tokens": 400,
}
_RATIOS = {"input": 0.2, "cache_read": 0.02, "cache_write": 0.25, "output": 1.0}


def _calibrated(settings: Settings, entry: dict[str, Any], ratios: dict[str, float] | None) -> None:
    """Save one calibrated rate, with the CLI's kind ratios when given.

    Args:
        settings: Settings with ``local_state_dir``.
        entry: The rate entry.
        ratios: The codex kind ratios, or ``None`` for a state saved before SKY-1140.
    """
    path = calibration_state.state_path(settings)
    assert path is not None
    state: dict[str, Any] = {"status": "done", "rates": [entry]}
    if ratios is not None:
        state["kind_ratios"] = {"codex": ratios}
    calibration_state.write_state(path, state)


def test_usage_kinds_split_the_prompt_into_input_and_cache_tokens() -> None:
    """Prompt tokens hold the cache reads and both cache writes; the rest is input."""
    assert plan_share.usage_kinds(_USAGE) == {"input": 100, "cache_read": 9_000, "cache_write": 1_000, "output": 500}
    assert plan_share.weighted_tokens(_RATIOS, _USAGE) == pytest.approx(20 + 180 + 250 + 500)
    assert plan_share.usage_kinds({"prompt_tokens": True, "completion_tokens": "7"}) == {
        "input": 0,
        "cache_read": 0,
        "cache_write": 0,
        "output": 0,
    }


def test_a_kinds_rate_meters_weighted_tokens(tmp_path) -> None:
    """A share seeded from a kinds rate counts output-equivalent tokens; a call without usage counts raw tokens."""
    settings = _settings(tmp_path)
    entry = {"cli": "codex", "limit": "weekly", "model": "openai/gpt-5.5", "percent_per_million_tokens": 1_000.0}
    _calibrated(settings, {**entry, "method": "kinds"}, _RATIOS)
    register_run(settings, "b1", [_share(percent=50.0)], {"codex": _quota(40.0)}, [("codex", "openai/gpt-5.5")])
    reader = _Reader(40.0, 40.0)

    meter_call(settings, "b1", cli="codex", model=None, tokens=10_600, usage=_USAGE, read_quotas=reader)
    run = read_run(settings, "b1")
    assert run is not None
    [state] = run["shares"]
    assert state["kind_ratios"] == _RATIOS
    assert state["tokens"] == pytest.approx(950.0)
    assert draw_percent(state) == pytest.approx(0.95)

    meter_call(settings, "b1", cli="codex", model=None, tokens=10_600, read_quotas=reader)
    run = read_run(settings, "b1")
    assert run is not None
    assert run["shares"][0]["tokens"] == pytest.approx(950.0 + 10_600)


def test_an_old_total_rate_still_meters_raw_tokens(tmp_path) -> None:
    """A rate saved before SKY-1140 has no method; its share counts every token the same, as before."""
    settings = _settings(tmp_path)
    entry = {"cli": "codex", "limit": "weekly", "model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0}
    _calibrated(settings, entry, _RATIOS)
    register_run(settings, "b1", [_share(percent=50.0)], {"codex": _quota(40.0)}, [("codex", "openai/gpt-5.5")])

    meter_call(settings, "b1", cli="codex", model=None, tokens=10_600, usage=_USAGE, read_quotas=_Reader(40.0))

    run = read_run(settings, "b1")
    assert run is not None
    [state] = run["shares"]
    assert state["seeded_rate"] == pytest.approx(1e-4)
    assert state["kind_ratios"] is None
    assert state["tokens"] == 10_600
    assert calibration_state.seeded_calibration(settings, "codex", "weekly") == (pytest.approx(1e-4), None)


def _calibrated_rates(settings: Settings, entries: list[dict[str, Any]], ratios: dict[str, float]) -> None:
    """Save several calibrated codex weekly rates with the CLI's kind ratios.

    Args:
        settings: Settings with ``local_state_dir``.
        entries: ``(model, percent per million tokens, method)`` of each rate, as dicts.
        ratios: The codex kind ratios.
    """
    path = calibration_state.state_path(settings)
    assert path is not None
    rates = [{"cli": "codex", "limit": "weekly", **entry} for entry in entries]
    calibration_state.write_state(path, {"status": "done", "rates": rates, "kind_ratios": {"codex": ratios}})


@pytest.mark.parametrize("bad", [["x"], "x", {"codex": "x"}])
def test_saved_ratios_that_are_not_objects_are_ignored(tmp_path, bad: Any) -> None:
    """A bad ``kind_ratios`` map and a rate entry that is not an object do not break the seed.

    Args:
        tmp_path: Pytest fixture.
        bad: The saved ``kind_ratios`` value.
    """
    settings = _settings(tmp_path)
    path = calibration_state.state_path(settings)
    assert path is not None
    rate = {
        "cli": "codex",
        "limit": "weekly",
        "model": "openai/gpt-5.5",
        "percent_per_million_tokens": 100.0,
        "method": "kinds",
        "kind_ratios": _RATIOS,
    }
    calibration_state.write_state(path, {"status": "done", "rates": ["x", rate], "kind_ratios": bad})

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.5"]) == (
        pytest.approx(1e-4),
        _RATIOS,
    )


@pytest.mark.parametrize("bad", [None, "0.2", True, float("nan"), float("inf")])
def test_a_saved_ratio_that_is_not_a_finite_number_meters_at_the_heaviest_weight(tmp_path, bad: Any) -> None:
    """A bad saved ratio counts as 1, so the seed can only meter high, and it never raises.

    Args:
        tmp_path: Pytest fixture.
        bad: The saved input ratio.
    """
    settings = _settings(tmp_path)
    _calibrated_rates(
        settings,
        [{"model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0, "method": "kinds", "error_bound": 0.0}],
        {**_RATIOS, "input": bad},
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.5"]) == (
        pytest.approx(1e-4),
        {**_RATIOS, "input": 1.0},
    )


@pytest.mark.parametrize(("total_rate", "expected"), [(120.0, 1.25e-4), (300.0, 3e-4)])
def test_a_fallback_over_mixed_methods_seeds_a_total_rate_that_draws_at_least_as_much(
    tmp_path, total_rate: float, expected: float
) -> None:
    """With no model match, a kinds rate times the heaviest ratio competes with each total rate.

    Args:
        tmp_path: Pytest fixture.
        total_rate: The saved total rate, in percent per million tokens.
        expected: The seeded rate per token.
    """
    settings = _settings(tmp_path)
    ratios = {"input": 0.2, "cache_read": 0.02, "cache_write": 1.25, "output": 1.0}
    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0, "method": "kinds"},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": total_rate},
        ],
        ratios,
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/o9"]) == (
        pytest.approx(expected),
        None,
    )
    # A model match still takes that model's own rate and method.
    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.5"]) == (
        pytest.approx(1e-4),
        ratios,
    )


def test_matching_rates_of_mixed_methods_or_ratios_seed_a_total_rate_that_draws_at_least_as_much(tmp_path) -> None:
    """Two run models with a kinds scale and a total rate do not compare; neither do scales of other ratios."""
    settings = _settings(tmp_path)
    models = ["openai/gpt-5.5", "openai/gpt-5.4"]
    heavy = {**_RATIOS, "cache_write": 1.25}
    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 500.0, "method": "kinds"},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": 200.0},
        ],
        _RATIOS,
    )

    # The kinds scale alone would meter the total model's cache reads 20 times low.
    assert calibration_state.seeded_calibration(settings, "codex", "weekly", models) == (pytest.approx(5e-4), None)

    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 500.0, "method": "kinds"},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": 450.0, "method": "kinds", "kind_ratios": heavy},
        ],
        _RATIOS,
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", models) == (
        pytest.approx(450.0 * 1.25 / 1_000_000),
        None,
    )
    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.4"]) == (
        pytest.approx(4.5e-4),
        heavy,
    )


def test_a_fallback_over_one_method_keeps_the_highest_rate_and_its_ratios(tmp_path) -> None:
    """With no model match and only kinds rates, the highest rate wins with the CLI's ratios."""
    settings = _settings(tmp_path)
    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0, "method": "kinds"},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": 200.0, "method": "kinds"},
        ],
        _RATIOS,
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly") == (pytest.approx(2e-4), _RATIOS)


def test_a_seed_takes_the_worst_rate_its_error_bound_allows_so_it_never_meters_low(tmp_path) -> None:
    """A rate known within 10 % seeds at ``rate / 0.9``, the worst true rate; a negative bound keeps the rate.

    A bound that is not a number bounds nothing, so it gives no seed.
    """
    settings = _settings(tmp_path)
    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0, "method": "kinds", "error_bound": 0.1},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": 200.0, "method": "kinds", "error_bound": -1},
            {"model": "openai/gpt-5.3", "percent_per_million_tokens": 300.0, "method": "kinds", "error_bound": "x"},
        ],
        _RATIOS,
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.5"]) == (
        pytest.approx(1e-4 / 0.9),
        _RATIOS,
    )
    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.4"]) == (
        pytest.approx(2e-4),
        _RATIOS,
    )
    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.3"]) is None


def test_the_mixed_method_bound_uses_the_seeds_with_their_error_bounds(tmp_path) -> None:
    """The bound applies before the mixed-method max, so a kinds rate's bound lifts the total seed."""
    settings = _settings(tmp_path)
    heavy = {**_RATIOS, "cache_write": 1.25}
    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0, "method": "kinds", "error_bound": 0.2},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": 120.0},
        ],
        heavy,
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/o9"]) == (
        pytest.approx(100.0 / 0.8 * 1.25 / 1_000_000),
        None,
    )


@pytest.mark.parametrize("bound", [1.0, 3.0, float("inf"), float("nan")])
def test_a_rate_whose_bound_allows_any_true_rate_gives_no_seed_and_the_meter_learns_instead(
    tmp_path, bound: float
) -> None:
    """A bound of 1 or more puts no upper limit on the true rate; the share starts unseeded and learns its rate.

    Args:
        tmp_path: Pytest fixture.
        bound: The saved error bound.
    """
    settings = _settings(tmp_path)
    _calibrated_rates(
        settings,
        [
            {"model": "openai/gpt-5.5", "percent_per_million_tokens": 100.0, "method": "kinds", "error_bound": bound},
            {"model": "openai/gpt-5.4", "percent_per_million_tokens": 200.0, "method": "kinds", "error_bound": 0.1},
        ],
        _RATIOS,
    )

    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.5"]) is None
    # With no model match the highest rate is the seed; an unbounded one makes it unbounded too.
    assert calibration_state.seeded_calibration(settings, "codex", "weekly", ["openai/o9"]) is None
    register_run(settings, "b1", [_share(percent=1.5)], {"codex": _quota(40.0)}, [("codex", "openai/gpt-5.5")])
    reader = _Reader(40.0, 41.0, 42.0)
    messages = [meter_call(settings, "b1", cli="codex", model=None, tokens=1_000, read_quotas=reader) for _ in range(3)]

    assert messages[:2] == [None, None]
    assert messages[2] is not None


def test_a_seed_weighs_each_kind_at_least_at_its_prior(tmp_path) -> None:
    """A fitted ratio below the CLI's prior meters that kind at the prior; the fitted scale stays."""
    settings = _settings(tmp_path)
    fitted = {"input": 0.0, "cache_read": 0.0125, "cache_write": 0.125, "output": 1.0}
    _calibrated_rates(
        settings,
        [{"model": "openai/gpt-5.5", "percent_per_million_tokens": 1_000.0, "method": "kinds", "kind_ratios": fitted}],
        fitted,
    )
    register_run(settings, "b1", [_share(percent=50.0)], {"codex": _quota(40.0)}, [("codex", "openai/gpt-5.5")])
    usage = {"prompt_tokens": 1_000, "completion_tokens": 0, "total_tokens": 1_000}

    meter_call(settings, "b1", cli="codex", model=None, tokens=1_000, usage=usage, read_quotas=_Reader(40.0))

    run = read_run(settings, "b1")
    assert run is not None
    [state] = run["shares"]
    assert state["seeded_rate"] == pytest.approx(1e-3)
    assert state["kind_ratios"]["input"] == pytest.approx(0.125)
    assert state["tokens"] == pytest.approx(125.0)


def test_a_claude_seed_meters_cache_writes_at_the_one_hour_write_price(tmp_path) -> None:
    """Skynet marks Claude prompts for the 1-hour cache, whose writes cost twice the input: 0.4 of output."""
    settings = _settings(tmp_path)
    path = calibration_state.state_path(settings)
    assert path is not None
    fitted = {"input": 0.2, "cache_read": 0.02, "cache_write": 0.25, "output": 1.0}
    entry = {"cli": "claude", "limit": "weekly", "model": "m", "percent_per_million_tokens": 100.0}
    calibration_state.write_state(path, {"rates": [{**entry, "method": "kinds", "kind_ratios": fitted}]})

    found = calibration_state.seeded_calibration(settings, "claude", "weekly", ["m"])

    assert found is not None
    assert found[1] is not None
    assert found[1]["cache_write"] == pytest.approx(0.4)
