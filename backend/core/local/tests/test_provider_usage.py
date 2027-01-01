"""Tests for the added-provider usage list and its limit readers (fake files, keys and HTTP only)."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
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
    for name in (
        "OPENCODE_API_KEY",
        "OPENCODE_AUTH_CONTENT",
        "OPENCODE_DB",
        "CURSOR_AUTH_TOKEN",
        "CURSOR_API_KEY",
        "CURSOR_API_ENDPOINT",
    ):
        monkeypatch.delenv(name, raising=False)
    # The tests set the CLI's variables in this process's environment.
    monkeypatch.setattr(provider_usage, "cli_env", lambda: dict(os.environ))
    # The real Copilot CLI never starts in a test.
    monkeypatch.setattr(provider_usage, "find_cli", lambda _name: None)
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
        _entry("acp:devin", added=False, installed=False),
        _entry("acp:cursor", name="Grok Build"),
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
    grok = {"id": "acp:cursor", "name": "Grok Build", "usage_key": "grok"}
    opencode = {"id": "opencode", "name": "My OpenCode", "usage_key": "opencode"}
    gate = {"needs_access": True, "renews_sign_in": False}
    assert rows == [{**opencode, **gate, "accounts": accounts}, {**grok, **gate, "accounts": []}]
    # A damaged list of accounts does not take the provider away.
    (tmp_path / "cli-accounts" / "accounts.json").write_text("{damaged")
    assert [row["accounts"] for row in asyncio.run(provider_usage.providers())] == [[], []]


def test_only_a_cli_that_renews_its_sign_in_is_worth_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    """To open a CLI with a fixed key, or with a session that only ends, does not help a failed read."""

    async def _list() -> list[dict[str, Any]]:
        """Return an entry for each CLI whose saved sign-in Skynet reads.

        Returns:
            The entries.
        """
        return [_entry(provider_id) for provider_id in provider_usage._SIGN_IN_READERS]

    monkeypatch.setattr(registry, "provider_list", _list)
    rows = asyncio.run(provider_usage.providers())
    assert all(row["needs_access"] for row in rows)
    assert {row["id"]: row["renews_sign_in"] for row in rows} == {
        "acp:autohand": False,
        "acp:bob": True,
        "acp:cline": True,
        "acp:kilo": True,
        "acp:kimchi": False,
        "acp:kimi-code": True,
        "acp:nova": False,
        "acp:qwen-code": True,
        "acp:stakpak": False,
    }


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


RESET = "2026-12-21T15:00:00Z"


def _go_usage(**changes: Any) -> dict[str, Any]:
    """Write an OpenCode Go usage answer.

    Args:
        changes: The parts to replace.

    Returns:
        The body.
    """
    parts = {"rolling": 12, "weekly": 40, "monthly": 101}
    return {"usage": {name: {"percent": used, "resetsAt": RESET} for name, used in parts.items()} | changes}


def _write_opencode(tmp_path: Path, auth: Any = None, rows: list[tuple[str, int, int, Any]] | None = None) -> None:
    """Write OpenCode's fake sign-in files.

    Args:
        tmp_path: The test's folder.
        auth: The content of ``auth.json``; ``None`` writes no file.
        rows: The database rows: integration, active, time and value.
    """
    folder = tmp_path / "data" / "opencode"
    folder.mkdir(parents=True, exist_ok=True)
    if auth is not None:
        (folder / "auth.json").write_text(json.dumps(auth))
    if rows is None:
        return
    with sqlite3.connect(folder / "opencode.db") as conn:
        conn.execute(
            "CREATE TABLE credential (id INTEGER PRIMARY KEY, integration_id TEXT, active INTEGER, "
            "time_created INTEGER, value TEXT)"
        )
        conn.executemany(
            "INSERT INTO credential (integration_id, active, time_created, value) VALUES (?, ?, ?, ?)",
            [(*row[:3], json.dumps(row[3])) for row in rows],
        )


def _db_key(key: str, server: str | None = None) -> dict[str, Any]:
    """Write the value of a database credential.

    Args:
        key: The fake key.
        server: The server of the key.

    Returns:
        The value.
    """
    return {"type": "key", "key": key, **({"metadata": {"server": server}} if server else {})}


GO_AUTH = {"opencode-go": {"type": "api", "key": "fake-go"}}


@pytest.mark.parametrize("refused", [401, 403])
def test_opencode_tries_the_next_key_and_maps_three_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: int
) -> None:
    """A refused key is skipped; the next key's rolling, weekly and monthly use become 5h, 7d and month."""
    _write_opencode(tmp_path, GO_AUTH, [("opencode", 1, 1, _db_key("fake-console"))])
    seen: list[str] = []

    def _get(url: str, headers: dict[str, str], timeout: float) -> _Response:
        """Refuse the first fake key and answer the second.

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
        return _Response(refused) if len(seen) == 1 else _Response(200, _go_usage())

    monkeypatch.setattr(provider_usage.requests, "get", _get)
    provider_usage.allow("opencode")
    quota = provider_usage.read_quotas(["opencode"])["opencode"]
    assert seen == ["Bearer fake-console", "Bearer fake-go"]
    assert quota["status"] == "ok"
    assert [(w["window"], w["used_percent"]) for w in quota["windows"]] == [
        ("5h", 12.0),
        ("7d", 40.0),
        ("month", 100.0),
    ]


@pytest.mark.parametrize(
    "response",
    [
        _Response(401),
        _Response(500),
        _Response(200, {"usage": {}}),
        _Response(200, _go_usage(weekly={"percent": 40, "resetsAt": None})),
        _Response(200, _go_usage(weekly={"percent": None, "resetsAt": RESET})),
    ],
    ids=["refused", "server_error", "no_windows", "no_reset", "no_percent"],
)
def test_opencode_shows_no_part_of_an_answer(monkeypatch: pytest.MonkeyPatch, response: _Response) -> None:
    """Without all three limits the read failed."""
    monkeypatch.setenv("OPENCODE_API_KEY", "fake-env")
    monkeypatch.setattr(provider_usage.requests, "get", lambda *_a, **_k: response)
    assert provider_usage._opencode_quota()["status"] == "unavailable"


def test_opencode_auth_file_that_cannot_be_read_is_unavailable(tmp_path: Path) -> None:
    """A damaged file does not look like no sign-in."""
    _write_opencode(tmp_path)
    (tmp_path / "data" / "opencode" / "auth.json").write_text("{damaged")
    assert provider_usage._opencode_quota()["status"] == "unavailable"


CONSOLE = provider_usage._OPENCODE_CONSOLE


@pytest.mark.parametrize(
    ("auth", "rows", "env_key", "expected"),
    [
        (None, None, "fake-env", ["fake-env"]),
        (GO_AUTH, None, "fake-env", ["fake-go"]),
        ({"opencode": {"type": "api", "key": "fake-zen"}}, None, "", []),
        (None, [("opencode", 1, 1, _db_key("fake-db", CONSOLE))], "", ["fake-db"]),
        (None, [("opencode", 1, 1, _db_key("fake-other", "https://example.test"))], "", []),
        (
            GO_AUTH,
            [("opencode", 1, 1, _db_key("fake-db")), ("opencode-go", 1, 1, _db_key("fake-stored"))],
            "fake-env",
            ["fake-db", "fake-stored", "fake-go"],
        ),
        (GO_AUTH, [("opencode-go", 1, 1, _db_key("fake-stored"))], "fake-env", ["fake-env", "fake-stored", "fake-go"]),
        (
            GO_AUTH,
            [("opencode", 0, 1, _db_key("fake-db")), ("opencode-go", 1, 1, _db_key("fake-stored"))],
            "fake-env",
            ["fake-stored", "fake-go"],
        ),
        (
            None,
            [("opencode", 0, 9, _db_key("fake-off")), ("opencode", 1, 1, _db_key("fake-on"))],
            "",
            ["fake-on"],
        ),
        (
            None,
            [("opencode", 1, 9, {"type": "oauth"}), ("opencode", 1, 1, _db_key("fake-older"))],
            "",
            [],
        ),
    ],
    ids=[
        "environment",
        "stored_go_wins",
        "zen_key_ignored",
        "console",
        "other_server",
        "all_stored",
        "environment_connects_go",
        "inactive_console_stops_environment",
        "active_row_wins",
        "no_older_account",
    ],
)
def test_opencode_key_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth: Any,
    rows: list[tuple[str, int, int, Any]] | None,
    env_key: str,
    expected: list[str],
) -> None:
    """The keys come in the order in which OpenCode itself uses them."""
    _write_opencode(tmp_path, auth, rows)
    monkeypatch.setenv("OPENCODE_API_KEY", env_key)
    assert provider_usage._opencode_keys() == expected


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("OPENCODE_AUTH_CONTENT", json.dumps({"opencode-go": {"type": "api", "key": "fake-inline"}}), ["fake-inline"]),
        ("OPENCODE_DB", ":memory:", ["fake-go"]),
    ],
    ids=["inline_sign_in", "memory_database"],
)
def test_opencode_skips_a_database_that_it_does_not_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str, expected: list[str]
) -> None:
    """Inline sign-in data and a memory database leave the stored database out."""
    _write_opencode(tmp_path, GO_AUTH, [("opencode", 1, 1, _db_key("fake-db"))])
    monkeypatch.setenv(name, value)
    assert provider_usage._opencode_keys() == expected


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
    (db.parent / "auth.json").write_text(json.dumps({"opencode-go": {"type": "api", "key": "fake-auth"}}))
    monkeypatch.setattr(
        provider_usage,
        "_opencode_db_key",
        lambda path, integration: "fake-db" if (path, integration) == (db, "opencode") else None,
    )
    env = {name: value.replace("{root}", str(root)) for name, value in saved.items()}
    cli_settings.save_settings("opencode", {"env": env})
    # ``OPENCODE_DB`` moves the database only, not ``auth.json``.
    assert provider_usage._opencode_keys() == ["fake-db"] + (["fake-auth"] if "XDG_DATA_HOME" in saved else [])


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


def test_cursor_shows_a_part_without_a_total(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some plans send only the Auto and API parts."""
    monkeypatch.setenv("CURSOR_AUTH_TOKEN", "fake-token")
    monkeypatch.setattr(
        provider_usage.requests, "post", lambda *_a, **_k: _Response(200, {"planUsage": {"apiPercentUsed": 20}})
    )
    quota = provider_usage._cursor_quota()
    assert (quota["status"], quota["windows"]) == ("ok", [])
    assert [(m["name"], m["used_percent"]) for m in quota["models"]] == [("API", 20.0)]


def test_cursor_uses_its_own_endpoint_and_sends_no_api_key_there(monkeypatch: pytest.MonkeyPatch) -> None:
    """A token goes to the endpoint that the user set; an API key is exchanged only at Cursor's."""
    monkeypatch.setenv("CURSOR_API_ENDPOINT", "https://cursor.example.test/")
    monkeypatch.setenv("CURSOR_API_KEY", "fake-key")
    # The fixture fails the test on any call.
    assert provider_usage._cursor_quota()["status"] == "none"
    monkeypatch.setenv("CURSOR_AUTH_TOKEN", "fake-token")
    urls: list[str] = []

    def _post(url: str, **_kwargs: Any) -> _Response:
        """Keep the URL.

        Args:
            url: The URL.

        Returns:
            A usage answer.
        """
        urls.append(url)
        return _Response(200, {"planUsage": {"totalPercentUsed": 5}})

    monkeypatch.setattr(provider_usage.requests, "post", _post)
    assert provider_usage._cursor_quota()["status"] == "ok"
    assert urls == ["https://cursor.example.test/aiserver.v1.DashboardService/GetCurrentPeriodUsage"]


LATER = "2999-01-01T00:00:00Z"
PAST = "2020-01-01T00:00:00Z"


def _copilot(monkeypatch: pytest.MonkeyPatch, user: Any = None, **snapshots: Any) -> dict[str, Any]:
    """Read the quota of a fake Copilot answer.

    Args:
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
        user: The ``copilotUser`` of the sign-in.
        snapshots: The quota snapshots.

    Returns:
        The quota.
    """
    answers = {2: {"quotaSnapshots": snapshots}, 3: {"authInfo": {"copilotUser": user}}}
    monkeypatch.setattr(provider_usage, "_copilot_answers", lambda: answers)
    return provider_usage._copilot_quota()


def test_copilot_maps_premium_and_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """The premium requests are the month window; chat is its own row. A past date is no reset time."""
    quota = _copilot(
        monkeypatch,
        {"quota_reset_date": "2999-02-01"},
        premium_interactions={"remainingPercentage": 25, "resetDate": LATER},
        chat={"remainingPercentage": 90, "resetDate": PAST},
    )
    assert quota["status"] == "ok"
    [window] = quota["windows"]
    assert (window["window"], window["used_percent"], window["resets_at"][:10]) == ("month", 75, "2999-01-01")
    [chat] = quota["models"]
    assert (chat["name"], chat["used_percent"], chat["resets_at"][:10]) == ("Monthly chat", 10, "2999-02-01")


def test_copilot_with_only_a_chat_limit_shows_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plan without premium requests still shows its chat use."""
    quota = _copilot(
        monkeypatch,
        premium_interactions={"remainingPercentage": 0, "entitlementRequests": 0},
        chat={"remainingPercentage": 40},
    )
    assert (quota["status"], quota["windows"]) == ("ok", [])
    assert [(m["name"], m["used_percent"], m["resets_at"]) for m in quota["models"]] == [("Monthly chat", 60, None)]


@pytest.mark.parametrize(
    "premium",
    [
        {"remainingPercentage": 100, "isUnlimitedEntitlement": True},
        {"remainingPercentage": 0, "entitlementRequests": 0},
        {"entitlementRequests": 300},
        None,
    ],
    ids=["unlimited", "not_in_plan", "no_percent", "no_snapshot"],
)
def test_copilot_without_a_limit_has_no_usage_data(monkeypatch: pytest.MonkeyPatch, premium: Any) -> None:
    """A limit that the plan does not have is not shown as used up."""
    assert _copilot(monkeypatch, premium_interactions=premium)["status"] == "none"


# A server that also sends a notification and a request of its own with one of our ids.
COPILOT_SERVER = """
import json, sys


def send(message):
    body = json.dumps({"jsonrpc": "2.0", **message}).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n%s" % (len(body), body))
    sys.stdout.buffer.flush()


assert sys.argv[1:] == ["--headless", "--no-auto-update", "--stdio"]
send({"method": "started"})
while line := sys.stdin.buffer.readline():
    length = int(line.split(b":")[1])
    sys.stdin.buffer.readline()
    request = json.loads(sys.stdin.buffer.read(length))
    if request["method"] == "connect":
        send({"id": 1, "result": {}})
    elif request["method"] == "account.getQuota":
        send({"id": 2, "method": "ask", "params": {}})
        quota = {"premium_interactions": {"remainingPercentage": 25}}
        send({"id": 2, "result": {"quotaSnapshots": quota}})
    else:
        send({"id": 3, "error": {"message": "no sign-in"}})
"""


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        (COPILOT_SERVER, {1: {}, 2: {"quotaSnapshots": {"premium_interactions": {"remainingPercentage": 25}}}}),
        ("print('no message')", {}),
        ("", {}),
    ],
    ids=["answers", "other_output", "ends_at_once"],
)
def test_copilot_server_answers_are_read_by_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: str, expected: dict[int, Any]
) -> None:
    """The read keeps the results and ignores every other message."""
    (tmp_path / "home").mkdir()
    script = tmp_path / "copilot.py"
    script.write_text(server)
    monkeypatch.setattr(provider_usage, "find_cli", lambda _name: str(script))
    monkeypatch.setattr(provider_usage, "cli_argv", lambda program: [sys.executable, program])
    assert provider_usage._copilot_answers() == expected


def test_a_copilot_server_that_never_answers_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time limit ends the read, and no process stays."""
    (tmp_path / "home").mkdir()
    script = tmp_path / "copilot.py"
    script.write_text("import time; time.sleep(60)")
    monkeypatch.setattr(provider_usage, "_COPILOT_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(provider_usage, "find_cli", lambda _name: str(script))
    monkeypatch.setattr(provider_usage, "cli_argv", lambda program: [sys.executable, program])
    assert provider_usage._copilot_quota()["status"] == "none"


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


def test_limits_are_not_read_without_a_variable_from_a_password_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another sign-in on the computer does not stand in for the key that Skynet cannot read."""
    monkeypatch.setenv("CURSOR_API_KEY", "fake-cursor")
    provider_usage.allow("acp:cursor")
    place = {"provider": "work", "reference": "op://Work/api/key"}
    cli_settings.save_settings("acp:cursor", {"env": {"CURSOR_API_KEY": place}})
    assert provider_usage.read_quotas(["acp:cursor"])["acp:cursor"]["status"] == "unavailable"


def test_an_engine_in_wsl_gets_no_provider_limits_of_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skynet's own readers stay closed, also for a provider that the user allowed."""
    provider_usage.allow("opencode")
    monkeypatch.setattr(provider_usage, "quota", lambda *_a: pytest.fail("Windows was asked"))
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    quotas = provider_usage.read_quotas(["opencode", "acp:none"])
    assert {key: quota["status"] for key, quota in quotas.items()} == {"opencode": "unavailable", "acp:none": "none"}
