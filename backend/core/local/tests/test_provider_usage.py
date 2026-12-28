"""Tests for the added-provider usage list and its limit readers (fake files, keys and HTTP only)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import requests

from ...config import settings
from .. import cli_accounts, cli_settings, provider_usage
from ..chat_providers import muse, registry


class _Response:
    """A fake ``requests`` response."""

    def __init__(self, status: int, body: Any = None) -> None:
        """Store the status and the JSON body.

        Args:
            status: The HTTP status.
            body: The JSON body.
        """
        self.status_code = status
        self.ok = status < 400
        self._body = body

    def json(self) -> Any:
        """Return the JSON body.

        Returns:
            The body.
        """
        return self._body

    def raise_for_status(self) -> None:
        """Raise like ``requests`` for a 4xx or 5xx status.

        Raises:
            requests.HTTPError: The status is an error.
        """
        if not self.ok:
            raise requests.HTTPError(str(self.status_code))


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point HOME, XDG and the state folder at a temp dir, clear env keys, and fail on real HTTP.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    for name in ("OPENCODE_API_KEY", "OPENCODE_AUTH_CONTENT", "OPENCODE_DB", "CURSOR_AUTH_TOKEN", "CURSOR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))

    def _no_network(*_args: Any, **_kwargs: Any) -> None:
        """Fail a test that reaches the network.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("no real HTTP in tests")

    monkeypatch.setattr(provider_usage.requests, "get", _no_network)
    monkeypatch.setattr(provider_usage.requests, "post", _no_network)
    monkeypatch.setattr(muse, "_last_usage", None)
    provider_usage.clear_cache()


def _entry(provider_id: str, **fields: Any) -> dict[str, Any]:
    """Build a ``registry.provider_list`` entry.

    Args:
        provider_id: The provider id.
        **fields: Fields to override.

    Returns:
        The entry.
    """
    return {
        "id": provider_id,
        "name": provider_id.title(),
        "own_plan": True,
        "label": None,
        "enabled": True,
        "added": True,
        "installed": True,
    } | fields


def test_providers_lists_added_enabled_ones_without_the_quota_clis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quota CLIs, disabled or never-added providers and agents without an own plan stay out; labels win."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    work = cli_accounts.add("opencode").id
    entries = [
        _entry("claude-code"),
        _entry("opencode", label="My OpenCode"),
        _entry("pi", enabled=False),
        _entry("acp:cursor", added=False, installed=False),
        _entry("acp:grok-build"),
        _entry("acp:goose", own_plan=False),
    ]

    async def _list() -> list[dict[str, Any]]:
        """Return the fake entries.

        Returns:
            The entries.
        """
        return entries

    monkeypatch.setattr(registry, "provider_list", _list)
    rows = asyncio.run(provider_usage.providers())
    accounts = [{"id": cli_accounts.FIRST, "name": ""}, {"id": work, "name": ""}]
    grok = {"id": "acp:grok-build", "name": "Acp:Grok-Build", "usage_key": "grok", "needs_access": False}
    opencode = {"id": "opencode", "name": "My OpenCode", "usage_key": "opencode", "needs_access": True}
    assert rows == [{**opencode, "accounts": accounts}, {**grok, "accounts": []}]
    # A damaged list of accounts does not take the provider away.
    (tmp_path / "cli-accounts" / "accounts.json").write_text("{damaged")
    assert [row["accounts"] for row in asyncio.run(provider_usage.providers())] == [[], []]


def test_a_provider_without_a_reader_has_no_usage_data() -> None:
    """Skynet reads no limits for most agents."""
    assert provider_usage.quota("acp:goose", set())["status"] == "none"


def test_opencode_needs_access_and_reads_no_key_before_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the allow, the reader is not called."""
    monkeypatch.setattr(provider_usage, "_opencode_keys", lambda: pytest.fail("read a key without access"))
    assert provider_usage.read_quotas(["opencode"])["opencode"]["status"] == "needs_access"


def test_allow_persists_and_only_for_gated_providers() -> None:
    """The allow is stored in the state folder and refused for providers that need none."""
    assert provider_usage.allow("acp:goose") is False
    assert provider_usage.allow("opencode") is True
    assert provider_usage.allowed() == {"opencode"}


def test_opencode_reads_auth_json_and_maps_three_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 401 key is skipped; the next key's rolling, weekly and monthly use become 5h, 7d and month."""
    auth = tmp_path / "data" / "opencode" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(
        json.dumps({"opencode-go": {"type": "api", "key": "fake-1"}, "opencode": {"type": "api", "key": "fake-2"}})
    )
    seen: list[str] = []

    def _get(url: str, headers: dict[str, str], timeout: float) -> _Response:
        """Answer 401 for the first fake key and usage for the second.

        Args:
            url: The URL.
            headers: The headers.
            timeout: The timeout.

        Returns:
            The fake response.
        """
        assert url == provider_usage._OPENCODE_USAGE_URL
        assert timeout > 0
        seen.append(headers["Authorization"])
        if headers["Authorization"] == "Bearer fake-1":
            return _Response(401)
        return _Response(
            200,
            {
                "usage": {
                    "rolling": {"percent": 12, "resetsAt": "2026-12-21T15:00:00Z"},
                    "weekly": {"percent": 40, "resetsAt": None},
                    "monthly": {"percent": 101, "resetsAt": None},
                }
            },
        )

    monkeypatch.setattr(provider_usage.requests, "get", _get)
    provider_usage.allow("opencode")
    quota = provider_usage.read_quotas(["opencode"])["opencode"]
    assert seen == ["Bearer fake-1", "Bearer fake-2"]
    assert quota["status"] == "ok"
    assert [(w["window"], w["used_percent"]) for w in quota["windows"]] == [
        ("5h", 12.0),
        ("7d", 40.0),
        ("month", 100.0),
    ]


def test_opencode_db_key_needs_the_console_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a console key from the database is used; a key for another server is never sent."""
    db = tmp_path / "data" / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE credential (id INTEGER, integration_id TEXT, active INTEGER, time_created INTEGER, value TEXT)"
        )
        conn.execute(
            "INSERT INTO credential VALUES (1, 'opencode', 1, 1, ?)",
            (json.dumps({"type": "key", "key": "fake-db", "metadata": {"server": provider_usage._OPENCODE_CONSOLE}}),),
        )
        conn.execute(
            "INSERT INTO credential VALUES (2, 'opencode-go', 1, 1, ?)",
            (json.dumps({"type": "key", "key": "fake-other", "metadata": {"server": "https://example.test"}}),),
        )
    assert provider_usage._opencode_keys() == ["fake-db"]


@pytest.mark.parametrize(
    "saved",
    [
        {"XDG_DATA_HOME": "{root}"},
        {"OPENCODE_DB": "{root}/opencode/opencode.db"},
        # OpenCode reads a relative path from its data folder.
        {"XDG_DATA_HOME": "{root}", "OPENCODE_DB": "dev.db"},
    ],
    ids=["data-folder", "database", "relative-database"],
)
def test_the_opencode_key_is_in_the_folder_saved_in_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: dict[str, str]
) -> None:
    """Skynet starts OpenCode with the saved variables, so OpenCode's own key is where they point.

    Args:
        tmp_path: Holds the moved folder.
        monkeypatch: Replaces the read of OpenCode's database.
        saved: The saved variables; ``{root}`` is the moved folder.
    """
    root = tmp_path / "moved"
    db = root / "opencode" / ("dev.db" if saved.get("OPENCODE_DB") == "dev.db" else "opencode.db")
    db.parent.mkdir(parents=True)
    db.touch()
    (db.parent / "auth.json").write_text(json.dumps({"opencode": {"type": "api", "key": "fake-auth"}}))
    monkeypatch.setattr(provider_usage, "_opencode_db_keys", lambda path: ["fake-db"] if path == db else [])
    env = {name: value.replace("{root}", str(root)) for name, value in saved.items()}
    cli_settings.save_settings("opencode", {"env": env})
    # ``OPENCODE_DB`` moves the database only, not ``auth.json``.
    assert provider_usage._opencode_keys() == (["fake-auth"] if "XDG_DATA_HOME" in saved else []) + ["fake-db"]


def test_opencode_403_means_no_go_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key without OpenCode Go shows no usage data, not an error."""
    monkeypatch.setenv("OPENCODE_API_KEY", "fake-env")
    monkeypatch.setattr(provider_usage.requests, "get", lambda *_a, **_k: _Response(403))
    provider_usage.allow("opencode")
    assert provider_usage.read_quotas(["opencode"])["opencode"]["status"] == "none"


def test_cursor_exchanges_the_api_key_and_maps_the_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """The API key becomes a token; the total is the month window and Auto and API are model rows."""
    monkeypatch.setenv("CURSOR_API_KEY", "fake-cursor")
    provider_usage.allow("acp:cursor")
    calls: list[str] = []

    def _post(url: str, headers: dict[str, str], json: Any, timeout: float) -> _Response:
        """Answer the key exchange and the usage call.

        Args:
            url: The URL.
            headers: The headers.
            json: The body.
            timeout: The timeout.

        Returns:
            The fake response.
        """
        calls.append(url)
        if url.endswith("/auth/exchange_user_api_key"):
            assert headers["Authorization"] == "Bearer fake-cursor"
            return _Response(200, {"accessToken": "fake-token"})
        assert headers["Authorization"] == "Bearer fake-token"
        return _Response(
            200,
            {
                "billingCycleEnd": "1798761600000",
                "planUsage": {"totalPercentUsed": 30, "autoPercentUsed": 10, "apiPercentUsed": 20},
            },
        )

    monkeypatch.setattr(provider_usage.requests, "post", _post)
    quota = provider_usage.read_quotas(["acp:cursor"])["acp:cursor"]
    assert len(calls) == 2
    assert quota["status"] == "ok"
    assert quota["windows"][0]["window"] == "month"
    assert quota["windows"][0]["used_percent"] == 30.0
    assert quota["windows"][0]["resets_at"].startswith("2027-01-01")
    assert [(m["name"], m["used_percent"]) for m in quota["models"]] == [("Auto", 10.0), ("API", 20.0)]


def test_cursor_without_env_has_no_usage_data_and_a_failure_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """No env token means no read; a failed call is an error row."""
    provider_usage.allow("acp:cursor")
    assert provider_usage.read_quotas(["acp:cursor"])["acp:cursor"]["status"] == "none"
    provider_usage.clear_cache()
    monkeypatch.setenv("CURSOR_AUTH_TOKEN", "fake-token")
    monkeypatch.setattr(provider_usage.requests, "post", lambda *_a, **_k: _Response(500))
    assert provider_usage.read_quotas(["acp:cursor"])["acp:cursor"]["status"] == "unavailable"


def test_cursor_needs_access_and_sends_no_token_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the allow, the Cursor token goes to no endpoint."""
    monkeypatch.setenv("CURSOR_AUTH_TOKEN", "fake-token")

    def _post(*_args: Any, **_kwargs: Any) -> _Response:
        """Fail when called.

        Raises:
            AssertionError: Always, because no call may happen.
        """
        raise AssertionError("the token was sent before the allow")

    monkeypatch.setattr(provider_usage.requests, "post", _post)
    assert provider_usage.read_quotas(["acp:cursor"])["acp:cursor"]["status"] == "needs_access"


def test_quota_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second read inside the cache time makes no second call."""
    monkeypatch.setenv("CURSOR_AUTH_TOKEN", "fake-token")
    provider_usage.allow("acp:cursor")
    calls: list[int] = []

    def _post(*_args: Any, **_kwargs: Any) -> _Response:
        """Count the calls.

        Returns:
            A usage answer.
        """
        calls.append(1)
        return _Response(200, {"planUsage": {"totalPercentUsed": 5}})

    monkeypatch.setattr(provider_usage.requests, "post", _post)
    provider_usage.read_quotas(["acp:cursor"])
    provider_usage.read_quotas(["acp:cursor"])
    assert len(calls) == 1


def test_muse_reads_the_last_push(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before a push there is no data; after it, the session and weekly limits show."""
    assert provider_usage.read_quotas(["muse"])["muse"]["status"] == "none"
    monkeypatch.setattr(
        muse,
        "_last_usage",
        {
            "observedAtMs": 1,
            "tier": "pro",
            "window": {"usedPercent": 25, "windowDurationMins": 300, "resetsAtMs": 1798761600000},
            "weekly": {"usedPercent": 60, "resetsAtMs": None},
        },
    )
    quota = provider_usage.read_quotas(["muse"])["muse"]
    assert quota["status"] == "ok"
    assert [(w["window"], w["used_percent"]) for w in quota["windows"]] == [("5h", 25.0), ("7d", 60.0)]
