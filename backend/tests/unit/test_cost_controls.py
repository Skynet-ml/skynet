"""Unit tests for the P0 cost-control guardrails.

Covers the admission guards that bound platform cost without new infra: the
sign-up cap (:func:`accounts._enforce_signup_cap`), and the per-user concurrency
cap and manual pause switch (:func:`submissions._enforce_submission_admission`).

The guard logic is exercised with duck-typed fake stores, so no database is
required.
"""

from __future__ import annotations

from datetime import date

import pytest

from core.api.errors import DomainError
from core.api.routers import accounts, submissions
from core.config import settings


class _FakeStore:
    """Minimal duck-typed job store exposing only the counters the guards read."""

    def __init__(
        self,
        *,
        users: int = 0,
        monthly_active: int = 0,
        active: int = 0,
    ) -> None:
        """Record the fixed counts the guards will observe.

        Args:
            users: Value returned by :meth:`count_users`.
            monthly_active: Value returned by :meth:`count_monthly_active_users`.
            active: Number of active runs reported by :meth:`count_jobs_by_status`.
        """
        self._users = users
        self._monthly_active = monthly_active
        self._active = active

    def count_users(self) -> int:
        """Return the configured total-account count."""
        return self._users

    def count_monthly_active_users(self, month_start: date) -> int:
        """Return the configured monthly-active count.

        Args:
            month_start: First UTC date of the month, accepted for parity with
                the production store.

        Returns:
            The configured count.
        """
        return self._monthly_active

    def count_jobs_by_status(self, *, username: str) -> dict[str, int]:
        """Return the configured active-run count under a single status bucket."""
        return {"running": self._active}


class _NoCounterStore:
    """A store lacking the count methods, to exercise the getattr fall-throughs."""


def test_signup_cap_blocks_at_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """At or above ``max_total_users`` registration is refused with a 503 code."""
    monkeypatch.setattr(settings, "max_total_users", 10)
    monkeypatch.setattr(settings, "max_monthly_active_users", 0)

    with pytest.raises(DomainError) as exc:
        accounts._enforce_signup_cap(_FakeStore(users=10))

    assert exc.value.code == "accounts.signups_closed"
    assert exc.value.status_code == 503


def test_signup_cap_allows_below_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Below the cap, registration proceeds without raising."""
    monkeypatch.setattr(settings, "max_total_users", 10)
    monkeypatch.setattr(settings, "max_monthly_active_users", 0)

    accounts._enforce_signup_cap(_FakeStore(users=9))


def test_signup_cap_disabled_when_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cap of 0 disables the guard even when many accounts exist."""
    monkeypatch.setattr(settings, "max_total_users", 0)
    monkeypatch.setattr(settings, "max_monthly_active_users", 0)

    accounts._enforce_signup_cap(_FakeStore(users=1_000_000))


def test_signup_cap_skips_store_without_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    """A store without ``count_users`` is skipped rather than erroring."""
    monkeypatch.setattr(settings, "max_total_users", 1)
    monkeypatch.setattr(settings, "max_monthly_active_users", 0)

    accounts._enforce_signup_cap(_NoCounterStore())


def test_signup_cap_blocks_when_monthly_capacity_is_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full monthly-active population pauses further registrations."""
    monkeypatch.setattr(settings, "max_total_users", 0)
    monkeypatch.setattr(settings, "max_monthly_active_users", 10)

    with pytest.raises(DomainError) as exc:
        accounts._enforce_signup_cap(_FakeStore(monthly_active=10))

    assert exc.value.code == "accounts.signups_closed"
    assert exc.value.status_code == 503


def test_admission_paused_switch_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """The manual pause switch refuses submissions with a generic 503."""
    monkeypatch.setattr(settings, "submissions_paused", True)
    monkeypatch.setattr(settings, "max_concurrent_jobs_per_user", 0)

    with pytest.raises(DomainError) as exc:
        submissions._enforce_submission_admission(_FakeStore(), "alice")

    assert exc.value.code == "submission.capacity_reached"
    assert exc.value.status_code == 503


def test_admission_concurrency_cap_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the per-user active-run cap a submission is refused (429, limit param)."""
    monkeypatch.setattr(settings, "submissions_paused", False)
    monkeypatch.setattr(settings, "max_concurrent_jobs_per_user", 2)

    with pytest.raises(DomainError) as exc:
        submissions._enforce_submission_admission(_FakeStore(active=2), "alice")

    assert exc.value.code == "quota.concurrent_reached"
    assert exc.value.status_code == 429
    assert exc.value.params["limit"] == 2


def test_admission_concurrency_cap_allows_below(monkeypatch: pytest.MonkeyPatch) -> None:
    """Below the active-run cap the submission is admitted."""
    monkeypatch.setattr(settings, "submissions_paused", False)
    monkeypatch.setattr(settings, "max_concurrent_jobs_per_user", 2)

    submissions._enforce_submission_admission(_FakeStore(active=1), "alice")


def test_admission_concurrency_disabled_when_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """A concurrency cap of 0 disables the per-user guard."""
    monkeypatch.setattr(settings, "submissions_paused", False)
    monkeypatch.setattr(settings, "max_concurrent_jobs_per_user", 0)

    submissions._enforce_submission_admission(_FakeStore(active=1_000), "alice")


def test_admission_skips_store_without_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    """A store lacking ``count_jobs_by_status`` skips the concurrency check."""
    monkeypatch.setattr(settings, "submissions_paused", False)
    monkeypatch.setattr(settings, "max_concurrent_jobs_per_user", 1)

    submissions._enforce_submission_admission(_NoCounterStore(), "alice")


class _HistoricalSubscriberStore(_FakeStore):
    """Expose an old subscription method that admission must not consult."""

    def has_pro_plan(self, username: str) -> bool:
        """Fail if admission consults retired subscription entitlements.

        Args:
            username: Account under admission review.

        Raises:
            AssertionError: Always, because the retired entitlement must be ignored.
        """
        raise AssertionError("Retired subscription entitlement was consulted")


def test_admission_uses_common_concurrency_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply the baseline active-run cap even when historical subscription data exists.

    Args:
        monkeypatch: Configure baseline admission limits.
    """
    monkeypatch.setattr(settings, "submissions_paused", False)
    monkeypatch.setattr(settings, "max_concurrent_jobs_per_user", 2)
    submissions._enforce_submission_admission(_HistoricalSubscriberStore(active=1), "alice")
    with pytest.raises(DomainError) as exc:
        submissions._enforce_submission_admission(_HistoricalSubscriberStore(active=2), "alice")
    assert exc.value.params["limit"] == 2
