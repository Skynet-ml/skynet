"""Tests for core.config.Settings and its helpers."""

# pydantic-settings BaseSettings.__init__ accepts ``_env_file`` (and other
# leading-underscore kwargs) that mypy can't see without the dedicated plugin,
# so disable ``call-arg`` for this file.
# mypy: disable-error-code="call-arg"

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from core.config import Settings, app_env, legacy_env_name, read_secrets_file, with_legacy_env

_BACKEND_DIR = Path(__file__).resolve().parents[2]

_SETTINGS_ENV_VARS = (
    "REMOTE_DB_URL",
    "BACKEND_AUTH_SECRET",
    "APP_SECRETS_FILE",
    "SKYNET_SECRETS_FILE",
    "OPENAI_API_KEY",
    "WORKER_CONCURRENCY",
    "WORKER_POLL_INTERVAL",
    "WORKER_STALE_THRESHOLD",
    "JOB_MAX_ATTEMPTS",
    "EMBEDDING_INDEX_SWEEP_INTERVAL",
    "EMBEDDING_INDEX_SWEEP_BATCH_SIZE",
    "PROGRESS_EVENTS_PER_JOB_CAP",
    "CANCEL_POLL_INTERVAL",
    "DB_POOL_SIZE",
    "DB_POOL_MAX_OVERFLOW",
    "DB_POOL_RECYCLE",
    "DB_PGBOUNCER_TRANSACTION_MODE",
    "APP_CODE_VERSION",
    "SKYNET_CODE_VERSION",
    "ARTIFACTS_DIR",
    "LOGS_DIR",
    "DEFAULT_TIMEOUT",
    "HOST",
    "PORT",
    "API_PORT",
    "ALLOWED_ORIGINS",
    "MAX_JOBS_PER_USER",
    "MAX_TOTAL_USERS",
    "MAX_MONTHLY_ACTIVE_USERS",
    "MAX_CONCURRENT_JOBS_PER_USER",
    "SUBMISSIONS_PAUSED",
    "REDIS_URL",
    "RATE_LIMIT_SUBMISSIONS_PER_MINUTE",
    "RATE_LIMIT_ACCOUNT_REQUESTS_PER_HOUR",
    "ADMIN_USERNAMES",
    "QUOTA_OVERRIDES",
    "APP_ENVIRONMENT",
    "RAILWAY_ENVIRONMENT_NAME",
    "APP_GIT_SHA",
    "RAILWAY_GIT_COMMIT_SHA",
)


@pytest.fixture(autouse=True)
def _isolate_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear Settings-relevant env vars so every test starts from pure defaults.

    pydantic-settings reads ``os.environ`` even when ``_env_file=None``, so any
    value exported in the developer shell (or loaded from ``backend/.env``
    earlier in the process) would otherwise leak into default-value tests.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    for var in _SETTINGS_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
        monkeypatch.delenv(var.lower(), raising=False)


def test_settings_defaults_worker_threads() -> None:
    """Default ``worker_threads`` is 4 when no env var is set."""
    s = Settings(_env_file=None)

    assert s.worker_threads == 4


def test_settings_defaults_worker_poll_interval() -> None:
    """Default ``worker_poll_interval`` is 1.0 second."""
    s = Settings(_env_file=None)

    assert s.worker_poll_interval == 1.0


def test_settings_defaults_worker_stale_threshold() -> None:
    """Default ``worker_stale_threshold`` is 600.0 seconds."""
    s = Settings(_env_file=None)

    assert s.worker_stale_threshold == 600.0


def test_settings_defaults_storage_retention_caps() -> None:
    """Default storage retention caps are 5000 rows per job."""
    s = Settings(_env_file=None)

    assert s.progress_events_per_job_cap == 5000


def test_settings_defaults_job_max_attempts() -> None:
    """Default job retry cap is 3 attempts."""
    s = Settings(_env_file=None)

    assert s.job_max_attempts == 3


def test_settings_defaults_embedding_index_repair() -> None:
    """Embedding repair defaults to a one-minute interval and 25-row batch."""
    s = Settings(_env_file=None)

    assert s.embedding_index_sweep_interval_seconds == 60.0
    assert s.embedding_index_sweep_batch_size == 25


def test_settings_defaults_cancel_poll_interval() -> None:
    """Default ``cancel_poll_interval`` is 1.0 second."""
    s = Settings(_env_file=None)

    assert s.cancel_poll_interval == 1.0


def test_settings_defaults_db_pool_config() -> None:
    """Default DB pool settings are production-safe single-pod values."""
    s = Settings(_env_file=None)

    assert s.db_pool_size == 20
    assert s.db_pool_max_overflow == 20
    assert s.db_pool_recycle_seconds == 3600
    assert s.db_pgbouncer_transaction_mode is False


def test_settings_defaults_artifacts_dir() -> None:
    """Default ``artifacts_dir`` is ``"artifacts"``."""
    s = Settings(_env_file=None)

    assert s.artifacts_dir == "artifacts"


def test_settings_defaults_logs_dir() -> None:
    """Default ``logs_dir`` is ``"logs"``."""
    s = Settings(_env_file=None)

    assert s.logs_dir == "logs"


def test_settings_defaults_host() -> None:
    """Default ``host`` is ``"0.0.0.0"``."""
    s = Settings(_env_file=None)

    assert s.host == "0.0.0.0"


def test_settings_defaults_port() -> None:
    """Default ``port`` is 8000."""
    s = Settings(_env_file=None)

    assert s.port == 8000


def test_settings_defaults_max_jobs_per_user() -> None:
    """Default ``max_jobs_per_user`` is 100."""
    s = Settings(_env_file=None)

    assert s.max_jobs_per_user == 100


def test_settings_defaults_api_keys_are_none() -> None:
    """API key fields default to ``None`` when no env vars are exported."""
    s = Settings(_env_file=None)

    assert s.openai_api_key is None
    assert s.remote_db_url is None


def test_settings_env_override_worker_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """``WORKER_CONCURRENCY`` env var overrides ``worker_threads``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("WORKER_CONCURRENCY", "8")

    s = Settings(_env_file=None)

    assert s.worker_threads == 8


def test_settings_env_override_storage_retention_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Storage retention caps are configurable via environment.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("PROGRESS_EVENTS_PER_JOB_CAP", "123")

    s = Settings(_env_file=None)

    assert s.progress_events_per_job_cap == 123


def test_settings_env_override_job_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    """``JOB_MAX_ATTEMPTS`` env var overrides the retry cap.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("JOB_MAX_ATTEMPTS", "5")

    s = Settings(_env_file=None)

    assert s.job_max_attempts == 5


def test_settings_env_override_db_pool_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """DB pool settings are configurable via environment.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("DB_POOL_SIZE", "12")
    monkeypatch.setenv("DB_POOL_MAX_OVERFLOW", "8")
    monkeypatch.setenv("DB_POOL_RECYCLE", "900")
    monkeypatch.setenv("DB_PGBOUNCER_TRANSACTION_MODE", "true")

    s = Settings(_env_file=None)

    assert s.db_pool_size == 12
    assert s.db_pool_max_overflow == 8
    assert s.db_pool_recycle_seconds == 900
    assert s.db_pgbouncer_transaction_mode is True


def test_settings_code_version_prefers_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """``APP_CODE_VERSION`` provides the cached build version over the legacy name.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("APP_CODE_VERSION", "abcdef123456")
    monkeypatch.setenv("SKYNET_CODE_VERSION", "fedcba654321")

    s = Settings(_env_file=None)

    assert s.code_version == "abcdef123456"


def test_settings_code_version_falls_back_to_legacy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The legacy ``SKYNET_CODE_VERSION`` still works when the new name is unset.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("SKYNET_CODE_VERSION", "abcdef123456")

    s = Settings(_env_file=None)

    assert s.code_version == "abcdef123456"


def test_app_env_prefers_new_name() -> None:
    """The ``APP_*`` name wins when both spellings are set."""
    assert app_env("APP_X", environ={"APP_X": "new", "SKYNET_X": "old"}) == "new"


def test_app_env_falls_back_to_legacy_name() -> None:
    """The ``SKYNET_*`` name is used when the new one is absent or blank."""
    assert app_env("APP_X", environ={"SKYNET_X": "old"}) == "old"
    assert app_env("APP_X", environ={"APP_X": "", "SKYNET_X": "old"}) == "old"


def test_app_env_returns_default_when_neither_is_set() -> None:
    """Neither spelling set yields the default."""
    assert app_env("APP_X", environ={}) is None
    assert app_env("APP_X", "fallback", environ={}) == "fallback"


def test_app_env_reads_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an explicit mapping the helper reads ``os.environ``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.delenv("APP_ENV_PROBE", raising=False)
    monkeypatch.setenv("SKYNET_ENV_PROBE", "old")

    assert app_env("APP_ENV_PROBE") == "old"


def test_legacy_env_name_rejects_other_prefixes() -> None:
    """Only ``APP_*`` names have a legacy spelling."""
    assert legacy_env_name("APP_ANSWER_FILE") == "SKYNET_ANSWER_FILE"
    with pytest.raises(ValueError):
        legacy_env_name("OPENAI_BASE_URL")


def test_with_legacy_env_copies_new_names_only() -> None:
    """Child environments carry both spellings of every ``APP_*`` entry."""
    assert with_legacy_env({"APP_ANSWER_FILE": "a", "ASCENT_MODEL": "m", "PATH": "/bin"}) == {
        "APP_ANSWER_FILE": "a",
        "SKYNET_ANSWER_FILE": "a",
        "ASCENT_MODEL": "m",
        "PATH": "/bin",
    }


def test_with_legacy_env_overwrites_a_stale_legacy_value() -> None:
    """The new value wins, so code reading either spelling sees the same thing."""
    stale = {"SKYNET_BUDGET_RELAY_URL": "stale", "APP_BUDGET_RELAY_URL": "relay"}
    assert with_legacy_env(stale)["SKYNET_BUDGET_RELAY_URL"] == "relay"


def test_settings_env_override_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PORT`` env var overrides ``port``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("PORT", "9090")

    s = Settings(_env_file=None)

    assert s.port == 9090


def test_settings_env_override_cors_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ALLOWED_ORIGINS`` env var populates ``cors_origins`` verbatim.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://example.com,http://other.com")

    s = Settings(_env_file=None)

    assert s.cors_origins == "http://example.com,http://other.com"


def test_settings_env_override_admin_usernames(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ADMIN_USERNAMES`` env var populates ``admin_usernames`` verbatim.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "alice,bob")

    s = Settings(_env_file=None)

    assert s.admin_usernames == "alice,bob"


def test_settings_env_override_max_jobs_per_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """``MAX_JOBS_PER_USER`` env var overrides ``max_jobs_per_user``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("MAX_JOBS_PER_USER", "200")

    s = Settings(_env_file=None)

    assert s.max_jobs_per_user == 200


def test_settings_env_override_quota_overrides_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """``QUOTA_OVERRIDES`` env var populates ``quota_overrides_json``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", '{"power_user": 500}')

    s = Settings(_env_file=None)

    assert s.quota_overrides_json == '{"power_user": 500}'


def test_settings_env_override_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lowercase env var names still resolve thanks to ``case_sensitive=False``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("port", "7777")

    s = Settings(_env_file=None)

    assert s.port == 7777


def test_cors_origins_list_parses_defaults() -> None:
    """``cors_origins_list`` parses the default CSV into the two dev origins."""
    s = Settings(_env_file=None)

    result = s.cors_origins_list

    assert result == ["http://localhost:3000", "http://localhost:3001"]


def test_cors_origins_list_strips_whitespace(monkeypatch: pytest.MonkeyPatch) -> None:
    """``cors_origins_list`` trims surrounding whitespace from each entry.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ALLOWED_ORIGINS", "  http://a.com ,  http://b.com  ")

    s = Settings(_env_file=None)

    assert s.cors_origins_list == ["http://a.com", "http://b.com"]


def test_cors_origins_list_skips_empty_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """``cors_origins_list`` drops empty CSV entries.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://a.com,,http://b.com,")

    s = Settings(_env_file=None)

    assert s.cors_origins_list == ["http://a.com", "http://b.com"]


def test_cors_origins_list_single_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    """``cors_origins_list`` correctly handles a single-origin CSV.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://only.com")

    s = Settings(_env_file=None)

    assert s.cors_origins_list == ["http://only.com"]


def test_cors_origins_list_empty_string_returns_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty ``ALLOWED_ORIGINS`` env var yields an empty list.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ALLOWED_ORIGINS", "")

    s = Settings(_env_file=None)

    assert s.cors_origins_list == []


def test_admin_usernames_set_empty_by_default() -> None:
    """``admin_usernames_set`` is empty when no env var is exported."""
    s = Settings(_env_file=None)

    assert s.admin_usernames_set == frozenset()


def test_admin_usernames_set_parses_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    """``admin_usernames_set`` parses a CSV into a frozenset.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "alice,bob,carol")

    s = Settings(_env_file=None)

    assert s.admin_usernames_set == frozenset({"alice", "bob", "carol"})


def test_admin_usernames_set_lowercases(monkeypatch: pytest.MonkeyPatch) -> None:
    """``admin_usernames_set`` lower-cases each entry.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "Alice,BOB")

    s = Settings(_env_file=None)

    assert s.admin_usernames_set == frozenset({"alice", "bob"})


def test_admin_usernames_set_strips_whitespace(monkeypatch: pytest.MonkeyPatch) -> None:
    """``admin_usernames_set`` trims whitespace around each entry.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", " alice , bob ")

    s = Settings(_env_file=None)

    assert s.admin_usernames_set == frozenset({"alice", "bob"})


def test_admin_usernames_set_skips_empty_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """``admin_usernames_set`` drops empty CSV entries.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "alice,,bob,")

    s = Settings(_env_file=None)

    assert s.admin_usernames_set == frozenset({"alice", "bob"})


def test_get_user_quota_unknown_user_returns_default() -> None:
    """An unknown username gets the default ``max_jobs_per_user`` quota."""
    s = Settings(_env_file=None)

    result = s.get_user_quota("unknown_user")

    assert result == s.max_jobs_per_user


def test_get_user_quota_admin_uses_default_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """Admin usernames do not bypass quota enforcement.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "superadmin")

    s = Settings(_env_file=None)

    assert s.get_user_quota("superadmin") == 100


def test_get_user_quota_admin_case_does_not_change_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """Admin username casing has no effect on quota resolution.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "Admin")

    s = Settings(_env_file=None)

    assert s.get_user_quota("admin") == 100


def test_get_user_quota_override_int_returns_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """A per-user integer quota override wins over the default.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", json.dumps({"power_user": 500}))

    s = Settings(_env_file=None)

    assert s.get_user_quota("power_user") == 500


def test_get_user_quota_override_none_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """A per-user ``null`` override means unlimited (returns ``None``).

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", json.dumps({"researcher": None}))

    s = Settings(_env_file=None)

    assert s.get_user_quota("researcher") is None


def test_get_user_quota_override_independent_from_admin_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Per-user quota overrides apply independently from admin authorization.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("ADMIN_USERNAMES", "alice")
    monkeypatch.setenv("QUOTA_OVERRIDES", json.dumps({"alice": 50}))

    s = Settings(_env_file=None)

    assert s.get_user_quota("alice") == 50


def test_get_user_quota_non_admin_user_with_no_override_returns_max(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-admin users without an override get the configured ``max_jobs_per_user``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("MAX_JOBS_PER_USER", "75")
    monkeypatch.setenv("QUOTA_OVERRIDES", json.dumps({"other_user": 200}))

    s = Settings(_env_file=None)

    assert s.get_user_quota("regular_user") == 75


@pytest.mark.parametrize(
    ("username", "quota_json", "admin_csv", "expected"),
    [
        ("regular", "{}", "", 100),
        ("admin1", "{}", "admin1", 100),
        ("power", '{"power": 500}', "", 500),
        ("unlim", '{"unlim": null}', "", None),
        ("admin1", '{"admin1": 50}', "admin1", 50),
    ],
    ids=["regular_default", "admin_default", "override_int", "override_none", "admin_with_override"],
)
def test_get_user_quota_parametrized(
    monkeypatch: pytest.MonkeyPatch,
    username: str,
    quota_json: str,
    admin_csv: str,
    expected: int | None,
) -> None:
    """Parametrized check for override/default quota precedence.

    Args:
        monkeypatch: Pytest monkeypatch.
        username: The user to look up.
        quota_json: The quota override JSON.
        admin_csv: The admin user names.
        expected: The quota the lookup must give.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", quota_json)
    monkeypatch.setenv("ADMIN_USERNAMES", admin_csv)

    s = Settings(_env_file=None)

    assert s.get_user_quota(username) == expected


def test_settings_coerces_string_int_for_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PORT`` env var is coerced from string to int.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("PORT", "8080")

    s = Settings(_env_file=None)

    assert isinstance(s.port, int)
    assert s.port == 8080


def test_settings_coerces_string_float_poll_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """``WORKER_POLL_INTERVAL`` is coerced from string to float.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("WORKER_POLL_INTERVAL", "2.5")

    s = Settings(_env_file=None)

    assert isinstance(s.worker_poll_interval, float)
    assert s.worker_poll_interval == 2.5


def test_settings_valid_quota_overrides_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """A valid ``QUOTA_OVERRIDES`` JSON is parsed and applied to ``get_user_quota``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", '{"power_user": 500, "researcher": null}')

    s = Settings(_env_file=None)

    assert s.get_user_quota("power_user") == 500
    assert s.get_user_quota("researcher") is None


def test_settings_malformed_quota_overrides_json_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Malformed ``QUOTA_OVERRIDES`` JSON raises a validation error.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", "{not valid json")

    with pytest.raises(ValueError):  # pydantic.ValidationError inherits from ValueError
        Settings(_env_file=None)


def test_settings_empty_quota_overrides_json_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty ``QUOTA_OVERRIDES`` env var is normalised to ``"{}"``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", "")

    s = Settings(_env_file=None)

    assert s.get_user_quota("any_user") == s.max_jobs_per_user


def test_settings_quota_overrides_rejects_array_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """A JSON array is rejected — overrides must be an object.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", "[1, 2, 3]")

    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_settings_quota_overrides_rejects_string_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-int, non-null value is rejected by the validator.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", '{"alice": "unlimited"}')

    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_settings_quota_overrides_rejects_bool_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bool value is rejected (``True``/``False`` would silently coerce to 1/0).

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", '{"alice": true}')

    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_get_user_quota_lookup_is_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Override lookup matches regardless of casing in either env or query.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", '{"PowerUser": 500}')

    s = Settings(_env_file=None)

    assert s.get_user_quota("PowerUser") == 500
    assert s.get_user_quota("poweruser") == 500
    assert s.get_user_quota("POWERUSER") == 500


def test_quota_overrides_property_parses_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """``quota_overrides`` is cached: repeated reads return the same dict instance.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("QUOTA_OVERRIDES", '{"alice": 50}')

    s = Settings(_env_file=None)

    assert s.quota_overrides is s.quota_overrides


def test_settings_default_agent_models_use_shared_constant() -> None:
    """Both agents default to empty, so both follow the catalog's default."""
    s = Settings(_env_file=None)

    assert s.code_agent_model == ""


def test_settings_defaults_cost_guardrails() -> None:
    """Population caps are opt-in; the turn balance is guarded by default."""
    s = Settings(_env_file=None)

    assert s.max_total_users == 0
    assert s.max_monthly_active_users == 0
    assert s.max_concurrent_jobs_per_user == 0
    assert s.interactive_min_balance_cents == 5
    assert s.submissions_paused is False


def test_settings_defaults_rate_limits() -> None:
    """Rate-limit defaults: no Redis URL, no submission or upload cap, 20 account acts/hr."""
    s = Settings(_env_file=None)

    assert s.redis_url is None
    assert s.rate_limit_submissions_per_minute == 0
    assert s.rate_limit_attachments_per_hour == 0
    assert s.rate_limit_account_requests_per_hour == 20


def test_settings_rate_limits_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rate-limit knobs and the Redis URL are overridable from the environment.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("REDIS_URL", "redis://cache:6379/1")
    monkeypatch.setenv("RATE_LIMIT_SUBMISSIONS_PER_MINUTE", "5")
    monkeypatch.setenv("RATE_LIMIT_ACCOUNT_REQUESTS_PER_HOUR", "0")

    s = Settings(_env_file=None)

    assert s.redis_url == "redis://cache:6379/1"
    assert s.rate_limit_submissions_per_minute == 5
    assert s.rate_limit_account_requests_per_hour == 0


def test_settings_cost_guardrails_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each cost guardrail is overridable from its environment variable.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("MAX_TOTAL_USERS", "250")
    monkeypatch.setenv("MAX_MONTHLY_ACTIVE_USERS", "200")
    monkeypatch.setenv("MAX_CONCURRENT_JOBS_PER_USER", "3")
    monkeypatch.setenv("SUBMISSIONS_PAUSED", "true")

    s = Settings(_env_file=None)

    assert s.max_total_users == 250
    assert s.max_monthly_active_users == 200
    assert s.max_concurrent_jobs_per_user == 3
    assert s.submissions_paused is True


def test_settings_cost_guardrails_disable_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero is accepted (``ge=0``) and is the documented disable value for the caps.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("MAX_TOTAL_USERS", "0")
    monkeypatch.setenv("MAX_MONTHLY_ACTIVE_USERS", "0")
    monkeypatch.setenv("MAX_CONCURRENT_JOBS_PER_USER", "0")

    s = Settings(_env_file=None)

    assert s.max_total_users == 0
    assert s.max_monthly_active_users == 0
    assert s.max_concurrent_jobs_per_user == 0
    assert s.generalist_agent_model == ""


_PLATFORM_ENV_CASES = (
    ("app_environment", "APP_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME"),
    ("app_git_sha", "APP_GIT_SHA", "RAILWAY_GIT_COMMIT_SHA"),
)


@pytest.mark.parametrize(("field", "neutral", "railway"), _PLATFORM_ENV_CASES)
def test_platform_setting_reads_the_neutral_name(
    monkeypatch: pytest.MonkeyPatch, field: str, neutral: str, railway: str
) -> None:
    """The ECS task definitions set the neutral ``APP_*`` name.

    Args:
        monkeypatch: Pytest monkeypatch.
        field: The settings field.
        neutral: The neutral variable name.
        railway: The old Railway variable name.
    """
    monkeypatch.setenv(neutral, "from-neutral")
    assert getattr(Settings(_env_file=None), field) == "from-neutral"


@pytest.mark.parametrize(("field", "neutral", "railway"), _PLATFORM_ENV_CASES)
def test_platform_setting_ignores_the_railway_name(
    monkeypatch: pytest.MonkeyPatch, field: str, neutral: str, railway: str
) -> None:
    """Railway is gone, so its old variable name no longer feeds the setting.

    Args:
        monkeypatch: Pytest monkeypatch.
        field: The settings field.
        neutral: The neutral variable name.
        railway: The old Railway variable name.
    """
    monkeypatch.setenv(railway, "from-railway")
    assert getattr(Settings(_env_file=None), field) == ""


@pytest.mark.parametrize(("field", "neutral", "railway"), _PLATFORM_ENV_CASES)
def test_platform_setting_defaults_to_empty(field: str, neutral: str, railway: str) -> None:
    """A developer machine sets neither name.

    Args:
        field: The settings field.
        neutral: The neutral variable name.
        railway: The old Railway variable name.
    """
    assert getattr(Settings(_env_file=None), field) == ""


@pytest.mark.parametrize(
    ("environment", "railway", "expected"),
    [
        ("skynet-pr-161", None, True),
        (None, "skynet-pr-161", False),
        ("staging", None, False),
        ("production", "skynet-pr-161", False),
        (None, None, False),
    ],
)
def test_preview_detection_reads_only_app_environment(
    monkeypatch: pytest.MonkeyPatch, environment: str | None, railway: str | None, expected: bool
) -> None:
    """Only a ``-pr-<n>`` ``APP_ENVIRONMENT`` marks a preview; the Railway name is ignored.

    Args:
        monkeypatch: Pytest monkeypatch.
        environment: The ``APP_ENVIRONMENT`` value, or None.
        railway: The old Railway value, or None.
        expected: Whether the setting must mark a preview.
    """
    if environment is not None:
        monkeypatch.setenv("APP_ENVIRONMENT", environment)
    if railway is not None:
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", railway)
    assert Settings(_env_file=None).is_preview_environment is expected


def test_storage_quota_has_one_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use one 500 MiB storage budget for every account.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.delenv("USER_STORAGE_QUOTA_BYTES", raising=False)
    settings = Settings(_env_file=None)
    assert settings.user_storage_quota_bytes == 500 * 1024 * 1024
    assert "pro_storage_quota_bytes" not in Settings.model_fields
    assert "stripe_price_pro_monthly" not in Settings.model_fields


def _write_secrets(path: Path, values: dict[str, str]) -> Path:
    """Write a secrets file as the Mac app does: JSON with mode 0600.

    Args:
        path: The file to write.
        values: The secret names and values.

    Returns:
        The file.
    """
    path.write_text(json.dumps(values), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_settings_read_the_secrets_file_and_not_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read the database URL and the backend secret from the file, and leave os.environ without them (SKY-1182).

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest monkeypatch.
    """
    file = _write_secrets(
        tmp_path / "stack-secrets.json",
        {"REMOTE_DB_URL": "postgresql://u:file@/db", "BACKEND_AUTH_SECRET": "b" * 64, "AUTH_SECRET": "a" * 64},
    )
    monkeypatch.setenv("APP_SECRETS_FILE", str(file))
    monkeypatch.setenv("REMOTE_DB_URL", "postgresql://u:env@/db")
    settings = Settings(_env_file=None)
    assert settings.remote_db_url is not None
    assert settings.remote_db_url.get_secret_value() == "postgresql://u:file@/db"
    assert settings.backend_auth_secret is not None
    assert settings.backend_auth_secret.get_secret_value() == "b" * 64
    assert "BACKEND_AUTH_SECRET" not in os.environ
    assert os.environ["REMOTE_DB_URL"] == "postgresql://u:env@/db"


def test_the_secrets_file_can_hold_the_dev_dictation_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the Soniox key that a dev run of the Mac app puts in the secrets file.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest monkeypatch.
    """
    file = tmp_path / "stack-secrets.json"
    file.write_text('{"SONIOX_API_KEY": "dev-key"}', encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(file))
    key = Settings(_env_file=None).soniox_api_key
    assert key is not None
    assert key.get_secret_value() == "dev-key"


def test_settings_keep_the_environment_without_a_secrets_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the secrets from the environment when no file is named, as the hosted services do.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("BACKEND_AUTH_SECRET", "e" * 64)
    assert read_secrets_file() == {}
    settings = Settings(_env_file=None)
    assert settings.backend_auth_secret is not None
    assert settings.backend_auth_secret.get_secret_value() == "e" * 64


@pytest.mark.parametrize("content", ["[]", '{"BACKEND_AUTH_SECRET": 1}', "not json"])
def test_a_damaged_secrets_file_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str) -> None:
    """Refuse a secrets file that is not a JSON object of strings.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest monkeypatch.
        content: The file's text.
    """
    file = tmp_path / "stack-secrets.json"
    file.write_text(content, encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(file))
    with pytest.raises(ValueError):
        read_secrets_file()


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("ps"), reason="needs macOS ps -E (KERN_PROCARGS2)")
def test_a_backend_process_shows_no_secret_in_its_environment(tmp_path: Path) -> None:
    """Start a process as the Mac app starts the backend, and read its environment as another process can.

    ``ps -E`` reads ``KERN_PROCARGS2``, which no sandbox profile blocks. The
    process shows the file's path, so the probe sees its environment, but no
    secret value, although the process has loaded the secrets.

    Args:
        tmp_path: Pytest's temporary directory.
    """
    secret = "probe" + "c" * 59
    db_url = "postgresql://skynet:probe-db-password@/skynet"
    file = _write_secrets(tmp_path / "stack-secrets.json", {"REMOTE_DB_URL": db_url, "BACKEND_AUTH_SECRET": secret})
    # The child prints a digest, so the secret is in neither its argv nor its environment.
    code = (
        "import hashlib, sys; from core.config import settings; "
        "print(hashlib.sha256(settings.backend_auth_secret.get_secret_value().encode()).hexdigest(), flush=True); "
        "sys.stdin.read()"
    )
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "APP_SECRETS_FILE": str(file)}
    child = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=_BACKEND_DIR,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == hashlib.sha256(secret.encode()).hexdigest()
        seen = subprocess.run(
            ["ps", "-E", "-ww", "-p", str(child.pid), "-o", "command="], capture_output=True, text=True, check=True
        ).stdout
    finally:
        child.kill()
        child.wait()
    assert f"APP_SECRETS_FILE={file}" in seen
    assert secret not in seen
    assert "probe-db-password" not in seen
