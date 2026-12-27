"""Verify continuous-plan repeat rules and the plan's model swap."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.api.errors import DomainError
from core.api.model_billing import normalize_model_token_sources
from core.models import BlackboxRunRequest
from core.storage.models import Base, ContinuousCycleModel, ContinuousPlanModel
from core.worker import continuous
from core.worker.continuous import _swapped, find_better_models
from core.worker.continuous_schedule import ScheduleRule, legacy_rule, next_runs, runs_too_close

BERLIN = ZoneInfo("Europe/Berlin")


def _local(rule: ScheduleRule, after: datetime, count: int, anchor: datetime | None = None) -> list[datetime]:
    """Return the next run times in the rule's zone.

    Args:
        rule: The rule.
        after: Reference time.
        count: How many runs.
        anchor: Interval anchor.

    Returns:
        Local run times.
    """
    zone = ZoneInfo(rule.timezone)
    return [t.astimezone(zone) for t in next_runs(rule, after, anchor=anchor, count=count)]


def test_daily_keeps_the_wall_clock_time_across_daylight_saving() -> None:
    """09:00 in Berlin stays 09:00 the day after clocks move forward."""
    rule = ScheduleRule(frequency="daily", time="09:00", timezone="Europe/Berlin")
    runs = _local(rule, datetime(2026, 3, 28, 12, tzinfo=UTC), 2)
    assert [(t.day, t.hour, t.minute) for t in runs] == [(29, 9, 0), (30, 9, 0)]
    assert runs[0].utcoffset() != datetime(2026, 3, 28, 12, tzinfo=BERLIN).utcoffset()


def test_weekly_on_chosen_days_every_other_week() -> None:
    """Every 2 weeks on Monday and Thursday skips the off week, counted from the anchor."""
    rule = ScheduleRule(frequency="weekly", every=2, weekdays=[3, 0], time="08:00", timezone="UTC")
    anchor = datetime(2026, 10, 19, tzinfo=UTC)
    runs = _local(rule, anchor, 4, anchor=anchor)
    assert rule.weekdays == [0, 3]
    assert [t.date().isoformat() for t in runs] == ["2026-10-19", "2026-10-22", "2026-11-02", "2026-11-05"]


def test_hourly_every_three_hours_at_the_chosen_minute() -> None:
    """Every 3 hours from 01:20 runs at 01:20, 04:20, 07:20 and so on."""
    rule = ScheduleRule(frequency="hourly", every=3, time="01:20", timezone="UTC")
    anchor = datetime(2026, 10, 19, tzinfo=UTC)
    runs = _local(rule, datetime(2026, 10, 19, 2, tzinfo=UTC), 3, anchor=anchor)
    assert [(t.hour, t.minute) for t in runs] == [(4, 20), (7, 20), (10, 20)]


def test_hourly_phase_carries_across_midnight() -> None:
    """Every 5 hours keeps its 5-hour step through midnight instead of restarting at 00:00."""
    rule = ScheduleRule(frequency="hourly", every=5, time="00:00", timezone="UTC")
    anchor = datetime(2026, 10, 19, tzinfo=UTC)
    runs = next_runs(rule, datetime(2026, 10, 19, 21, tzinfo=UTC), anchor=anchor, count=2)
    assert [t.isoformat() for t in runs] == ["2026-10-20T01:00:00+00:00", "2026-10-20T06:00:00+00:00"]


def test_monthly_31st_falls_on_the_last_day_of_short_months() -> None:
    """The 31st runs on 28 February and 30 April rather than skipping them."""
    rule = ScheduleRule(frequency="monthly", month_day=31, time="12:00", timezone="UTC")
    runs = _local(rule, datetime(2027, 1, 31, 13, tzinfo=UTC), 3)
    assert [t.date().isoformat() for t in runs] == ["2027-02-28", "2027-03-31", "2027-04-30"]


def test_quarterly_counts_months_from_the_anchor() -> None:
    """Every 3 months on the 1st runs in January, April and July for a January anchor."""
    rule = ScheduleRule(frequency="monthly", every=3, month_day=1, time="06:00", timezone="UTC")
    anchor = datetime(2027, 1, 1, tzinfo=UTC)
    runs = _local(rule, anchor, 3, anchor=anchor)
    assert [t.month for t in runs] == [1, 4, 7]


def test_runs_are_strictly_after_the_reference_time() -> None:
    """A run exactly at the reference time is not returned again."""
    rule = ScheduleRule(frequency="daily", time="09:00", timezone="UTC")
    at = datetime(2026, 10, 19, 9, tzinfo=UTC)
    assert next_runs(rule, at)[0] == datetime(2026, 10, 20, 9, tzinfo=UTC)


def test_a_legacy_name_reads_as_a_rule() -> None:
    """Plans saved as ``daily``/``weekly`` become 09:00 UTC rules."""
    assert legacy_rule("daily").frequency == "daily"
    weekly = legacy_rule("weekly")
    assert (weekly.frequency, weekly.weekdays, weekly.time, weekly.timezone) == ("weekly", [0], "09:00", "UTC")


@pytest.mark.parametrize(
    "fields",
    [
        {"frequency": "weekly"},
        {"frequency": "daily", "every": 31},
        {"frequency": "monthly", "month_day": 32},
        {"frequency": "daily", "time": "9:00"},
        {"frequency": "daily", "timezone": "Nowhere/City"},
    ],
)
def test_impossible_rules_are_refused(fields: dict) -> None:
    """A rule with no weekday, too long an interval, a bad time or an unknown zone is refused."""
    with pytest.raises(ValidationError):
        ScheduleRule(**fields)


def test_a_skipped_slot_drops_only_that_check() -> None:
    """A skipped day keeps the repeat on the other days."""
    rule = ScheduleRule(frequency="daily", time="09:00", timezone="UTC", skip=["2026-10-20T09:00"])
    runs = next_runs(rule, datetime(2026, 10, 19, 10, tzinfo=UTC), count=2)
    assert runs == [datetime(2026, 10, 21, 9, tzinfo=UTC), datetime(2026, 10, 22, 9, tzinfo=UTC)]


def test_an_extra_slot_adds_one_check() -> None:
    """An extra slot adds a check the repeat does not have."""
    rule = ScheduleRule(frequency="weekly", weekdays=[0], time="09:00", timezone="UTC", extra=["2026-10-21T14:30"])
    runs = next_runs(rule, datetime(2026, 10, 19, 10, tzinfo=UTC), count=2)
    assert runs == [datetime(2026, 10, 21, 14, 30, tzinfo=UTC), datetime(2026, 10, 26, 9, tzinfo=UTC)]


def test_a_skipped_hour_drops_one_hourly_check() -> None:
    """On an hourly rule, a skipped slot drops one hour of that day."""
    rule = ScheduleRule(frequency="hourly", time="00:00", timezone="UTC", skip=["2026-10-19T11:00"])
    runs = next_runs(rule, datetime(2026, 10, 19, 10, tzinfo=UTC), count=2)
    assert runs == [datetime(2026, 10, 19, 12, tzinfo=UTC), datetime(2026, 10, 19, 13, tzinfo=UTC)]


def test_a_malformed_slot_is_refused() -> None:
    """A slot that is not a real date and time does not validate."""
    with pytest.raises(ValidationError):
        ScheduleRule(frequency="daily", skip=["2026-02-30T09:00"])


def test_skips_past_the_search_window_still_find_the_next_check() -> None:
    """Skipping the next two yearly checks finds the third instead of running out of window."""
    anchor = datetime(2026, 10, 19, 10, tzinfo=UTC)
    rule = ScheduleRule(
        frequency="monthly",
        every=12,
        month_day=1,
        time="09:00",
        timezone="UTC",
        skip=["2027-10-01T09:00", "2028-10-01T09:00"],
    )
    assert next_runs(rule, anchor, anchor=anchor) == [datetime(2029, 10, 1, 9, tzinfo=UTC)]


def test_hourly_checks_both_hours_of_the_fall_back_day() -> None:
    """When clocks go back, the repeated wall-clock hour is checked twice, so checks stay an hour apart."""
    rule = ScheduleRule(frequency="hourly", time="00:00", timezone="America/New_York")
    runs = next_runs(rule, datetime(2026, 11, 1, 4, 30, tzinfo=UTC), count=4)
    gaps = {later - earlier for earlier, later in pairwise(runs)}
    assert gaps == {timedelta(hours=1)}


@pytest.mark.parametrize(("every", "start"), [(2, "00:15"), (3, "02:15"), (12, "02:15")])
def test_a_rule_for_every_few_hours_never_runs_early_on_the_fall_back_day(every: int, start: str) -> None:
    """The repeated hour gives no extra run to a rule whose runs are more than an hour apart."""
    rule = ScheduleRule(frequency="hourly", every=every, time=start, timezone="Europe/Berlin")
    after = datetime(2027, 10, 30, 12, 0, tzinfo=BERLIN).astimezone(UTC)
    runs = next_runs(rule, after, anchor=after, count=8)
    assert min(later - earlier for earlier, later in pairwise(runs)) >= timedelta(hours=every)


def _run_request(model: dict[str, object]) -> BlackboxRunRequest:
    """Validate a repository run request with one reflection model.

    Args:
        model: The reflection model block.

    Returns:
        The validated request.
    """
    return BlackboxRunRequest.model_validate(
        {
            "objective": "optimize",
            "target": {"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}},
            "reflection_model_config": model,
            "scorer": {"kind": "python", "metric_code": "def score(output, expected):\n    return 1.0\n"},
        }
    )


def test_model_swap_keeps_the_owners_rules_and_drops_the_old_hosts() -> None:
    """A swap keeps ``ignore``, ``allow_fallbacks`` and ``sort`` and drops ``order`` and ``only`` (SKY-1078)."""
    rules = {"ignore": ["deepinfra"], "allow_fallbacks": False, "sort": "price"}
    block = {
        "name": "deepseek/deepseek-v4",
        "token_source": "byok",
        "byok_provider": "openrouter",
        "provider_routing": {"order": ["together"], "only": ["together"], **rules},
    }
    swapped = _swapped(block, {"name": "qwen/qwen-4", "byok_provider": "openrouter"})
    assert swapped == {**block, "name": "qwen/qwen-4", "provider_routing": rules}
    normalize_model_token_sources(_run_request(swapped))


def test_model_swap_with_only_old_hosts_drops_the_routing() -> None:
    """A swap whose routing named only the old model's hosts leaves no routing, so a direct key accepts it."""
    block = {
        "name": "deepseek/deepseek-v4",
        "token_source": "byok",
        "byok_provider": "openrouter",
        "provider_routing": {"only": ["together"]},
    }
    swapped = _swapped(block, {"name": "anthropic/claude-x", "byok_provider": "anthropic"})
    assert swapped == {"name": "anthropic/claude-x", "token_source": "byok", "byok_provider": "anthropic"}
    normalize_model_token_sources(_run_request(swapped))
    with pytest.raises(DomainError) as error:
        normalize_model_token_sources(_run_request({**swapped, "provider_routing": block["provider_routing"]}))
    assert error.value.code == "submission.byok_route_unsupported"


def _picker(*ranked: dict[str, Any]) -> Any:
    """Build a model finder that offers the ranked models in order.

    Args:
        *ranked: ``{"name", "byok_provider"}`` picks, best first.

    Returns:
        A ``pick_model`` callable.
    """

    def pick(_store: Any, _user: str, current: dict[str, Any], skip: frozenset[str]) -> dict[str, Any] | None:
        """Return the best ranked model that is not skipped and not the current one.

        Args:
            _store: Unused job store.
            _user: Unused username.
            current: The role's current block.
            skip: Model names to pass over.

        Returns:
            The pick, or ``None`` when no model is left.
        """
        return next((m for m in ranked if m["name"] not in skip and m["name"] != current["name"]), None)

    return pick


def _plan() -> Any:
    """Return a plan that may switch the reflection model and has tried nothing.

    Returns:
        A plan stand-in.
    """
    return SimpleNamespace(
        permitted={"reflection_model": True}, username="alice", baseline_snapshot=None, incumbent_optimization_id=None
    )


_IGNORING = {
    "name": "deepseek/deepseek-v4",
    "token_source": "byok",
    "byok_provider": "openrouter",
    "provider_routing": {"ignore": ["anthropic", "deepinfra"]},
}
_DIRECT = {"name": "anthropic/claude-x", "byok_provider": "anthropic"}
_ROUTED = {"name": "qwen/qwen-4", "byok_provider": "openrouter"}


@pytest.fixture
def hosts(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, ...]]:
    """Answer OpenRouter host lookups from a dict instead of the network.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        Endpoints by model slug, each a tag or an endpoint dict; a missing slug has no known hosts.
    """
    table: dict[str, tuple[Any, ...]] = {}

    def endpoints(model: str) -> tuple[dict[str, Any], ...]:
        """Return the table's endpoints for an ``openrouter/...`` model id."""
        assert model.startswith("openrouter/")
        rows = table.get(model.removeprefix("openrouter/"), ())
        return tuple(row if isinstance(row, dict) else {"tag": row} for row in rows)

    monkeypatch.setattr(continuous, "openrouter_endpoints", endpoints)
    return table


def test_a_model_the_ignore_list_cannot_reach_gives_the_next_best_its_turn(hosts: dict[str, Any]) -> None:
    """A direct key on an ignored host is passed over for a model OpenRouter can still serve."""
    hosts["qwen/qwen-4"] = ("deepinfra/fp8", "together")
    blocked: list[str] = []
    found = find_better_models(None, _plan(), {"reflection_model": _IGNORING}, _picker(_DIRECT, _ROUTED), blocked)
    assert found == {"reflection_model": _ROUTED}
    assert blocked == ["anthropic/claude-x"]


def test_a_model_blocked_for_both_roles_is_named_once(hosts: dict[str, Any]) -> None:
    """A model the ignore list blocks for the task and reflection roles appears once in the reason."""
    plan = _plan()
    plan.permitted = {"task_model": True, "reflection_model": True}
    blocked: list[str] = []
    models = {"task_model": _IGNORING, "reflection_model": _IGNORING}
    assert find_better_models(None, plan, models, _picker(_DIRECT), blocked) == {}
    assert blocked == ["anthropic/claude-x"]


def test_an_openrouter_model_on_ignored_hosts_only_is_blocked(hosts: dict[str, Any]) -> None:
    """When every OpenRouter endpoint of a model is ignored, nothing swaps and the model is named."""
    hosts["qwen/qwen-4"] = ("deepinfra/fp8", "deepinfra")
    blocked: list[str] = []
    found = find_better_models(None, _plan(), {"reflection_model": _IGNORING}, _picker(_ROUTED), blocked)
    assert found == {}
    assert blocked == ["qwen/qwen-4"]


def test_unknown_openrouter_hosts_let_the_swap_go_ahead(hosts: dict[str, Any]) -> None:
    """A failed host lookup does not block, because OpenRouter applies ``ignore`` on every call."""
    blocked: list[str] = []
    found = find_better_models(None, _plan(), {"reflection_model": _IGNORING}, _picker(_ROUTED), blocked)
    assert found == {"reflection_model": _ROUTED}
    assert blocked == []


def test_an_endpoint_that_is_down_still_counts_as_a_host(hosts: dict[str, Any]) -> None:
    """A short outage on the only host ``ignore`` allows does not block the swap with a wrong reason."""
    hosts["qwen/qwen-4"] = ("deepinfra", {"tag": "together", "status": -1})
    blocked: list[str] = []
    found = find_better_models(None, _plan(), {"reflection_model": _IGNORING}, _picker(_ROUTED), blocked)
    assert (found, blocked) == ({"reflection_model": _ROUTED}, [])


@pytest.mark.parametrize(
    ("better", "ignore"),
    [
        ({"name": "gemini/gemini-x", "byok_provider": "google"}, "google-ai-studio"),
        ({"name": "together_ai/llama-x", "byok_provider": "together"}, "together"),
        ({"name": "moonshot/kimi-x", "byok_provider": "moonshot"}, "moonshotai"),
        ({"name": "gemini/gemini-x"}, "google-ai-studio"),
    ],
)
def test_a_direct_key_is_checked_under_the_openrouter_host_name(better: dict[str, Any], ignore: str) -> None:
    """``ignore`` holds OpenRouter host slugs, so a direct key's vault slug is mapped before the check."""
    block = {**_IGNORING, "provider_routing": {"ignore": [ignore]}}
    blocked: list[str] = []
    assert find_better_models(None, _plan(), {"reflection_model": block}, _picker(better), blocked) == {}
    assert blocked == [better["name"]]


@pytest.mark.parametrize("routing", [{"sort": "price"}, {"allow_fallbacks": False}, {"ignore": ["deepinfra"]}])
def test_a_direct_key_the_rules_do_not_exclude_swaps_without_the_routing(routing: dict[str, Any]) -> None:
    """Routing that does not ignore the direct host lets the swap go ahead, and the direct block drops it."""
    block = {**_IGNORING, "provider_routing": routing}
    blocked: list[str] = []
    found = find_better_models(None, _plan(), {"reflection_model": block}, _picker(_DIRECT), blocked)
    assert (found, blocked) == ({"reflection_model": _DIRECT}, [])
    swapped = _swapped(block, _DIRECT)
    assert "provider_routing" not in swapped
    normalize_model_token_sources(_run_request(swapped))


def test_a_cycle_with_no_reachable_model_is_skipped_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check records ``continuous.run_rejected`` naming the blocked model, and the plan stays active."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[ContinuousPlanModel.__table__, ContinuousCycleModel.__table__])
    with Session(engine) as session, session.begin():
        plan = ContinuousPlanModel(
            username="alice",
            source_optimization_id="run-1",
            incumbent_optimization_id="run-1",
            status=continuous.PLAN_ACTIVE,
            schedule="weekly",
            permitted={"reflection_model": True},
            cycle_budget_cents=20,
        )
        session.add(plan)
        session.flush()
        cycle = ContinuousCycleModel(
            plan_id=plan.id, slot="2026-12-01T09:00", month="2026-12", status="checking", lease_token="lease"
        )
        session.add(cycle)
        session.flush()
        plan_id, cycle_id = plan.id, cycle.id
    store = SimpleNamespace(
        engine=engine,
        find_job_by_idempotency_key=lambda _user, _key: None,
        get_job=lambda _id, include_payload: {"payload": {"reflection_model_config": _IGNORING}},
    )
    monkeypatch.setattr(
        continuous, "StripeBillingService", lambda engine: SimpleNamespace(spendable_cents=lambda _u: 10_000)
    )
    continuous.process_cycle(store, cycle_id, "lease", pick_model=_picker(_DIRECT))
    with Session(engine) as session:
        cycle = session.get(ContinuousCycleModel, cycle_id)
        plan = session.get(ContinuousPlanModel, plan_id)
        assert (cycle.status, cycle.detail_code) == ("skipped", "continuous.run_rejected")
        assert cycle.detail_params == {
            "reason": "the provider routing ignore list leaves no host for anthropic/claude-x"
        }
        assert plan.status == continuous.PLAN_ACTIVE


def test_same_model_swap_keeps_its_provider_routing() -> None:
    """A swap that keeps the model keeps the owner's routing for it."""
    block = {"name": "deepseek/deepseek-v4", "token_source": "managed", "provider_routing": {"only": ["together"]}}
    assert _swapped(block, {"name": "deepseek/deepseek-v4"}) == block


def test_a_one_time_rule_runs_once_at_its_wall_clock_time() -> None:
    """The single time is read in the rule's zone, and nothing follows it."""
    rule = ScheduleRule(frequency="once", timezone="Asia/Jerusalem", extra=["2026-12-05T08:30"])
    at = datetime(2026, 12, 5, 6, 30, tzinfo=UTC)
    assert next_runs(rule, at - timedelta(days=3), count=5) == [at]
    assert next_runs(rule, at) == []


@pytest.mark.parametrize(("slot", "close"), [("08:01", True), ("08:00", False), ("09:59", True), ("10:00", False)])
def test_an_added_run_keeps_one_hour_from_the_others(slot: str, close: bool) -> None:
    """Exactly one hour before or after a planned run is allowed, one minute less is not.

    Args:
        slot: The added run's time; the planned run is at 09:00.
        close: Whether it is refused.
    """
    rule = ScheduleRule(frequency="daily", time="09:00", timezone="UTC", extra=[f"2026-12-05T{slot}"])
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert runs_too_close(rule, now, timedelta(hours=1)) is close
    assert not runs_too_close(rule, now + timedelta(days=10), timedelta(hours=1))
