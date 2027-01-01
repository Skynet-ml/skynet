"""Tests: each Factory Droid account has its own folder, sign-in and limits.

Every key and token here is made up. The Keychain, Factory's service and Droid itself are fakes.
"""

from __future__ import annotations

import base64
import json
import logging
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import local_accounts, local_cli_usage
from core.config import settings
from core.local import (
    cli_accounts,
    cli_quota,
    cli_sandbox,
    cli_settings,
    droid_credentials,
    droid_usage,
    host_login,
    mac_credentials,
)
from core.local.chat_providers import acp_registry
from core.local.chat_providers.acp import AcpError
from core.local.cli_accounts import DROID, FIRST
from core.local.cli_login_folders import LoginFolderError

_KEY = bytes(range(32))
_OTHER_KEY = bytes(32)
_MAC_FILE, _OLD_FILE, _PLAIN_FILE = "auth.v2.loginkeychain", "auth.v2.keyring", "auth.v2.file"
_MAC_ITEM, _OLD_ITEM = "auth-encryption-key-security-cli", "auth-encryption-key"
_RESET = "2099-01-02T03:04:05+00:00"


def _text(key: bytes) -> str:
    """Write a key as Droid keeps it.

    Args:
        key: The key.

    Returns:
        Its base64 text.
    """
    return base64.b64encode(key).decode()


def _token(name: str, ends_in: float = 3600) -> str:
    """Make a token that Factory did not sign.

    Args:
        name: The user's name.
        ends_in: The seconds until it ends.

    Returns:
        The JWT.
    """
    claims = {"sub": f"user-{name}", "email": f"{name}@example.com", "exp": time.time() + ends_in}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"head.{body}.secret-{name}"


def _seal(token: Any, key: bytes = _KEY) -> str:
    """Encrypt a sign-in as Droid does.

    Args:
        token: The access token.
        key: The key.

    Returns:
        The file's text.
    """
    plain = json.dumps({"access_token": token, "refresh_token": "secret-refresh"}).encode()
    iv = bytes(range(16))
    sealed = AESGCM(key).encrypt(iv, plain, None)
    return ":".join(_text(part) for part in (iv, sealed[-16:], sealed[:-16]))


def _save(home: Path, text: str, name: str = _MAC_FILE) -> None:
    """Put one file in a home's Droid folder.

    Args:
        home: The home.
        text: The file's text.
        name: The file's name.
    """
    folder = home / ".factory"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def _pool(used: Any, end: Any = _RESET) -> dict[str, Any]:
    """Make one pool of Factory's answer.

    Args:
        used: The percent of each window.
        end: The end of each window.

    Returns:
        The pool.
    """
    return {name: {"usedPercent": used, "windowEnd": end} for name in ("fiveHour", "weekly", "monthly")}


def _answer(standard: Any = 2, core: Any = 3) -> dict[str, Any]:
    """Make Factory's answer.

    Args:
        standard: The used percent of the plan.
        core: The used percent of the Droid Core pool.

    Returns:
        The answer.
    """
    return {"usesTokenRateLimitsBilling": True, "limits": {"standard": _pool(standard), "core": _pool(core)}}


class _Reply:
    """A streamed answer of ``requests``."""

    def __init__(self, status: int, body: bytes) -> None:
        """Keep the answer.

        Args:
            status: The status code.
            body: The body.
        """
        self.status_code = status
        self._body = body

    def __enter__(self) -> Self:
        """Open the answer.

        Returns:
            The answer.
        """
        return self

    def __exit__(self, *_error: object) -> None:
        """Close the answer.

        Args:
            *_error: Unused.
        """

    def iter_content(self, size: int) -> Iterator[bytes]:
        """Give the body in parts.

        Args:
            size: The size of a part.

        Yields:
            The parts.
        """
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


class _World:
    """The fake Keychain and the fake Factory service."""

    def __init__(self, home: Path) -> None:
        """Start with one key and no answers.

        Args:
            home: The user's home.
        """
        self.home = home
        self.items: dict[str, str | int] = {_MAC_ITEM: _text(_KEY)}
        self.replies: dict[str, Any] = {}
        self.asked: list[tuple[str, str, dict[str, Any]]] = []
        self.commands: list[list[str]] = []

    def run(self, command: list[str], **_options: Any) -> SimpleNamespace:
        """Answer as ``/usr/bin/security`` does. No other program may start.

        Args:
            command: The command.
            **_options: Unused.

        Returns:
            The ended process.
        """
        assert command[:2] == ["/usr/bin/security", "find-generic-password"], command
        assert command[command.index("-s") + 1] == "Factory CLI"
        self.commands.append(command)
        item = self.items.get(command[command.index("-a") + 1], 44)
        return SimpleNamespace(returncode=item if isinstance(item, int) else 0, stdout=f"{item}\n")

    def get(self, url: str, *, auth: Any, **options: Any) -> _Reply:
        """Answer as Factory does.

        Args:
            url: The address.
            auth: Adds the token.
            **options: The other options.

        Returns:
            The answer.
        """
        token = auth(requests.Request("GET", url).prepare()).headers["Authorization"].removeprefix("Bearer ")
        self.asked.append((url, token, options))
        reply = self.replies.get(token, _answer())
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return _Reply(reply, b"{}")
        return _Reply(200, reply if isinstance(reply, bytes) else json.dumps(reply).encode())


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    """Use an empty home and state folder, macOS, and the two fakes.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Yields:
        The fakes.
    """
    home = tmp_path / "home"
    home.mkdir()
    fakes = _World(home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("FACTORY_API_KEY", raising=False)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(droid_credentials, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(
        mac_credentials,
        "subprocess",
        SimpleNamespace(
            run=fakes.run, SubprocessError=subprocess.SubprocessError, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE
        ),
    )
    monkeypatch.setattr(droid_usage.requests, "get", fakes.get)
    cli_quota.clear_quota_cache()
    yield fakes
    cli_quota.clear_quota_cache()


def _add(name: str, *, signed_in: bool = True) -> tuple[str, Path]:
    """Add a Droid account.

    Args:
        name: The user's name in its token.
        signed_in: Whether it has a sign-in.

    Returns:
        The account's id and folder.
    """
    account = cli_accounts.add(DROID).id
    folder = cli_accounts.folder(DROID, account)
    if signed_in:
        _save(folder, _seal(_token(name)))
    return account, folder


def test_a_sign_in_opens_with_the_key_of_the_keychain(world: _World) -> None:
    """The sign-in has the token and who it is, and its text shows no token."""
    token = _token("ann")
    _save(world.home, _seal(token))
    found = droid_credentials.read_sign_in(world.home)
    assert found is not None
    assert (found.access_token, found.email, found.account_id) == (token, "ann@example.com", "user-ann")
    assert found.expires_at == pytest.approx(time.time() + 3600, abs=60)
    assert "secret" not in repr(found)


@pytest.mark.parametrize(
    "text",
    [
        _seal(_token("ann"), _OTHER_KEY),
        "not a sign-in",
        "a:b:c",
        "!!:!!:!!",
        "::",
        _seal(_token("ann")) + ":more",
        _seal(None),
        _seal(7),
    ],
    # The sealed token holds the time, and each parallel worker must see the same names.
    ids=["other-key", "plain-text", "three-letters", "bad-base64", "empty-parts", "extra-part", "null", "number"],
)
def test_a_sign_in_that_does_not_open_gives_one_plain_error(world: _World, text: str) -> None:
    """A wrong key and a damaged file give the same error, with no value in it."""
    _save(world.home, text)
    with pytest.raises(LoginFolderError) as error:
        droid_credentials.read_sign_in(world.home)
    assert str(error.value) == "Skynet could not read the Droid sign-in."


def test_no_sign_in_asks_the_keychain_for_nothing(world: _World) -> None:
    """A home with no sign-in file is signed out."""
    assert droid_credentials.read_sign_in(world.home) is None
    assert world.commands == []


def test_the_newest_secure_file_comes_first_and_the_plain_file_last(world: _World) -> None:
    """Skynet reads the files in Droid's own order, and goes on when one does not open."""
    world.items[_OLD_ITEM] = _text(_OTHER_KEY)
    _save(world.home, _seal(_token("mac")))
    _save(world.home, _seal(_token("old"), _OTHER_KEY), _OLD_FILE)
    _save(world.home, _seal(_token("plain"), _OTHER_KEY), _PLAIN_FILE)
    _save(world.home, _text(_OTHER_KEY), "auth.v2.key")

    def email() -> str:
        """Read the sign-in.

        Returns:
            Its email.
        """
        found = droid_credentials.read_sign_in(world.home)
        assert found is not None
        return found.email

    assert email() == "mac@example.com"
    # 44: the Keychain has no such item. 51: the user did not allow the read.
    for answer in (44, 51, "bad key", _text(b"short")):
        world.items[_MAC_ITEM] = answer
        assert email() == "old@example.com"
    del world.items[_OLD_ITEM]
    assert email() == "plain@example.com"


def test_another_system_reads_only_the_plain_file(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """There is no ``security`` program there."""
    monkeypatch.setattr(droid_credentials, "sys", SimpleNamespace(platform="linux"))
    _save(world.home, _seal(_token("secure")), _OLD_FILE)
    with pytest.raises(LoginFolderError):
        droid_credentials.read_sign_in(world.home)
    _save(world.home, _seal(_token("plain")), _PLAIN_FILE)
    _save(world.home, _text(_KEY), "auth.v2.key")
    found = droid_credentials.read_sign_in(world.home)
    assert found is not None
    assert found.email == "plain@example.com"
    assert world.commands == []


def test_the_request_follows_no_redirect_and_ends_soon(world: _World) -> None:
    """The token goes to Factory's address only."""
    token = _token("ann")
    assert droid_usage.read_limits(token) == _answer()
    [(url, sent, options)] = world.asked
    assert (url, sent) == ("https://api.factory.ai/api/billing/limits", token)
    assert options == {"timeout": 10.0, "allow_redirects": False, "stream": True}


@pytest.mark.parametrize(
    "reply",
    [302, 404, 500, b"<html>", b"[]", b"7", b" " * 300_000 + b"{}", requests.ConnectionError("secret"), b"[" * 200_000],
)
def test_an_odd_answer_shows_no_limits(world: _World, caplog: pytest.LogCaptureFixture, reply: Any) -> None:
    """The state is ``unavailable``, and nothing of the answer or the token is in the document or the log."""
    caplog.set_level(logging.DEBUG)
    token = _token("ann")
    _save(world.home, _seal(token))
    world.replies[token] = reply
    quota = cli_quota.read_droid_quota(settings)
    assert (quota["status"], quota["windows"]) == ("unavailable", [])
    assert "secret" not in json.dumps(quota) + caplog.text
    assert token not in json.dumps(quota) + caplog.text


@pytest.mark.parametrize("why", ["old", 401, 403])
def test_a_sign_in_that_factory_refuses_is_unavailable(world: _World, why: str | int) -> None:
    """Droid must renew the sign-in, so this is no sign-out. An old token is not sent."""
    token = _token("ann", -5 if why == "old" else 3600)
    _save(world.home, _seal(token))
    world.replies[token] = why
    assert cli_quota.read_droid_quota(settings)["status"] == "unavailable"
    assert len(world.asked) == (0 if why == "old" else 1)


def test_no_sign_in_asks_for_one(world: _World) -> None:
    """Without a sign-in file the state is ``reconnect``, for each account."""
    _add("bob", signed_in=False)
    assert cli_quota.read_droid_quota(settings)["status"] == "reconnect"
    [added] = cli_quota.read_account_quotas(wait_seconds=30)["droid"]["accounts"]
    assert added["quota"]["status"] == "reconnect"
    assert world.asked == []


def test_the_plan_is_in_the_windows_and_droid_core_in_the_models() -> None:
    """The app knows the rows of the Droid Core pool by these names."""
    windows, core = cli_quota.parse_droid_limits(_answer(2, 100))
    assert [(row["window"], row["used_percent"]) for row in windows] == [("5h", 2), ("7d", 2), ("month", 2)]
    assert [(row["name"], row["used_percent"]) for row in core] == [
        ("Droid Core session", 100),
        ("Droid Core weekly", 100),
        ("Droid Core monthly", 100),
    ]
    assert all(row["resets_at"] for row in (*windows, *core))


def test_a_window_with_no_end_has_not_started() -> None:
    """``windowEnd: null`` gives the percent and no reset time."""
    windows, _ = cli_quota.parse_droid_limits({"limits": {"standard": _pool(0, None)}})
    assert [(row["used_percent"], row["resets_at"]) for row in windows] == [(0, None)] * 3


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        {},
        {"limits": None},
        {"limits": []},
        {"limits": {"standard": 1, "core": "x"}},
        {"limits": {"standard": {"fiveHour": 1, "weekly": {}, "monthly": {"usedPercent": "2"}}}},
        {"limits": {"standard": _pool(float("nan"))}},
        {"limits": {"standard": _pool(True)}},
    ],
)
def test_a_part_that_does_not_parse_is_left_out(answer: Any) -> None:
    """The service is not documented, so no form of its answer is an error."""
    assert cli_quota.parse_droid_limits(answer) == ([], [])


def test_two_accounts_show_their_own_limits(world: _World) -> None:
    """Each read uses the sign-in of its account."""
    _save(world.home, _seal(_token("ann")))
    account, folder = _add("bob")
    token = droid_credentials.read_sign_in(folder)
    assert token is not None
    world.replies[token.access_token] = _answer(40)
    first = cli_quota.read_first_droid_quota(settings, wait_seconds=30)
    # The first read saves the email, and the next answer shows it as the name.
    cli_quota.read_account_quotas(wait_seconds=30)
    droid = cli_quota.read_account_quotas(wait_seconds=30)["droid"]
    assert (first["windows"][0]["used_percent"], first["account"]["email"]) == (2, "ann@example.com")
    [added] = droid["accounts"]
    assert (added["id"], added["name"]) == (account, "bob@example.com")
    assert added["quota"]["windows"][0]["used_percent"] == 40
    assert (droid["order"], droid["account_name"]) == ([FIRST, account], "ann@example.com")


@pytest.mark.parametrize(("standard", "core", "used_up"), [(100, 0, True), (99, 100, False), (0, 0, False)])
def test_only_the_plan_marks_an_account_used_up(world: _World, standard: int, core: int, used_up: bool) -> None:
    """A full Droid Core pool stops no other model."""
    _save(world.home, _seal(_token("ann")))
    _, folder = _add("bob")
    sign_in = droid_credentials.read_sign_in(folder)
    assert sign_in is not None
    world.replies[sign_in.access_token] = _answer(standard, core)
    first, added = cli_accounts.accounts(DROID)
    answers = cli_quota.used_up_accounts(settings, [first, added], wait_seconds=30)
    assert answers == {FIRST: False, added.id: used_up}


def test_an_unknown_use_does_not_mark_an_account(world: _World) -> None:
    """An old sign-in says nothing about the use."""
    _save(world.home, _seal(_token("ann", -5)))
    [first] = cli_accounts.accounts(DROID)
    assert cli_quota.used_up_accounts(settings, [first], wait_seconds=30) == {FIRST: None}


def test_a_colon_id_is_safe_on_disk_and_in_keys(world: _World, tmp_path: Path) -> None:
    """No folder name has a colon, and a login key and a subagent pick keep the whole id."""
    account, folder = _add("bob")
    assert ":" not in str(folder.relative_to(tmp_path))
    assert cli_accounts.folder_env(DROID, account) == {"FACTORY_HOME_OVERRIDE": str(folder)}
    assert host_login._account_of(f"{DROID}@{account}") == (DROID, account)
    chat = tmp_path / "chat"
    cli_accounts.remember(DROID, account, chat)
    assert cli_accounts.recorded(DROID, chat) == account
    assert cli_accounts.folder_env(DROID, FIRST) == {}


def test_a_colon_id_is_safe_in_the_routes(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account routes take the id as the app sends it, with and without an escape."""
    account, _ = _add("bob")
    app = FastAPI()
    app.include_router(local_accounts.create_local_accounts_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="u", role="user", groups=())
    monkeypatch.setattr(settings, "local_mode", True)
    client = TestClient(app)
    for provider in (DROID, DROID.replace(":", "%3A")):
        answer = client.get(f"/local/host-cli/accounts/{provider}/{account}/status")
        assert answer.status_code == 200, answer.text
        assert answer.json()["signed_in"] is True


def test_an_added_account_shares_the_setup_and_not_the_sign_in(world: _World) -> None:
    """The user's settings, skills, MCP servers and droids are links; the sign-in, chats and logs are not."""
    user = world.home / ".factory"
    for name in ("skills", "droids", "commands", "plugins", "sessions", "logs", "cache"):
        (user / name).mkdir(parents=True)
    for name in ("settings.json", "mcp.json", "AGENTS.md", "mcp-oauth.json", _MAC_FILE, _PLAIN_FILE, "auth.v2.key"):
        (user / name).write_text("mine")
    account, folder = _add("bob", signed_in=False)
    cli_accounts.folder_env(DROID, account)
    own = folder / ".factory"
    assert {path.name for path in own.iterdir()} == {
        "skills",
        "droids",
        "commands",
        "plugins",
        "settings.json",
        "mcp.json",
        "AGENTS.md",
    }
    assert (own / "settings.json").read_text() == "mine"
    assert (own / "skills").resolve() == (user / "skills").resolve()


async def test_a_sign_out_leaves_the_other_accounts_alone(world: _World) -> None:
    """Only the files of that account go. No program starts, and the shared key stays."""
    _save(world.home, _seal(_token("ann")))
    account, folder = _add("bob")
    other, other_folder = _add("cy")
    _save(folder, "x", _PLAIN_FILE)
    _save(folder, "x", "auth.v2.key")
    assert [cli_accounts.signed_in(DROID, each) for each in (FIRST, account, other)] == [True] * 3
    await cli_accounts.sign_out(DROID, account)
    assert [cli_accounts.signed_in(DROID, each) for each in (FIRST, account, other)] == [True, False, True]
    assert not any((folder / ".factory" / name).exists() for name in (_MAC_FILE, _PLAIN_FILE, "auth.v2.key"))
    assert droid_credentials.read_sign_in(world.home) is not None
    assert droid_credentials.read_sign_in(other_folder) is not None


def test_the_switch_is_on_until_the_user_turns_it_off(world: _World) -> None:
    """The settings of Droid have the switch, on by default."""
    [field] = [row for row in cli_settings.fields_for(DROID) if row["key"] == "autoSwitchAccount"]
    assert (field["kind"], field["default"]) == ("toggle", True)
    assert cli_settings.switches_accounts(DROID)
    cli_settings.save_settings(DROID, {"values": {"autoSwitchAccount": False}})
    assert not cli_settings.switches_accounts(DROID)


@pytest.mark.parametrize("added", [True, False])
def test_the_usage_page_shows_droid_once(world: _World, monkeypatch: pytest.MonkeyPatch, added: bool) -> None:
    """Droid is one of ``clis`` and never one of ``providers``. It is in neither when the user did not add it."""
    _save(world.home, _seal(_token("ann")))
    account, _ = _add("bob")

    async def providers() -> list[dict[str, Any]]:
        """List the added providers.

        Returns:
            The rows.
        """
        row = {"usage_key": None, "needs_access": False}
        return [{"id": name, "name": name, **row} for name in ("acp:goose", *([DROID] if added else []))]

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage, "local_cli_usage", lambda *_args: {"clis": []})
    monkeypatch.setattr(local_cli_usage, "read_cli_quotas", lambda _settings: {})
    monkeypatch.setattr(local_cli_usage.provider_usage, "providers", providers)
    monkeypatch.setattr(
        local_cli_usage.provider_usage, "read_quotas", lambda ids: {each: {"status": "none"} for each in ids}
    )
    app = FastAPI()
    app.include_router(local_cli_usage.create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="u", role="user", groups=())
    # The first read saves the emails, and the next answer shows them as the names.
    TestClient(app).get("/local/cli-usage")
    body = TestClient(app).get("/local/cli-usage")
    assert body.status_code == 200
    assert "secret" not in body.text
    assert [row["id"] for row in body.json()["providers"]] == ["acp:goose"]
    if not added:
        assert body.json()["clis"] == []
        return
    [droid] = body.json()["clis"]
    assert (droid["cli"], droid["account_name"], droid["order"]) == ("droid", "ann@example.com", [FIRST, account])
    assert [row["name"] for row in droid["quota"]["models"]] == [
        "Droid Core session",
        "Droid Core weekly",
        "Droid Core monthly",
    ]
    assert [(row["id"], row["quota"]["status"]) for row in droid["accounts"]] == [(account, "ok")]


@pytest.mark.parametrize(
    ("agent", "message", "data", "limited"),
    [
        ("factory-droid", "Internal error", {"details": "402 Payment Required"}, True),
        ("factory-droid", "Usage limit reached for this plan", None, True),
        ("factory-droid", "Internal error", {"details": "500 at step 1402"}, False),
        ("factory-droid", "Rate limited, try again", None, False),
        ("goose", "Usage limit reached for this plan", None, False),
    ],
)
def test_droids_words_for_a_used_up_plan_are_a_limit(agent: str, message: str, data: Any, limited: bool) -> None:
    """Droid gives no code for it, so only its own words count."""
    session = _session(agent)
    assert session.limit_reached(AcpError(message, code=-32603, data=data)) is limited


def _session(agent: str) -> Any:
    """Make a chat session of a registry agent without a start.

    Args:
        agent: The agent's id.

    Returns:
        The session.
    """
    factory = acp_registry.RegistryProviderFactory(SimpleNamespace(), {"id": agent, "name": agent})  # ty: ignore[invalid-argument-type]
    return factory._session_class()


def test_a_saved_key_does_not_reach_an_added_account(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Droid uses a key before the sign-in, so the turn would count on another account."""
    monkeypatch.setattr(cli_settings, "keys_env", lambda _provider: {"FACTORY_API_KEY": "secret-key"})
    session = _session("factory-droid")
    assert session.launch_env()["FACTORY_API_KEY"] == "secret-key"
    session._added_account = True
    assert "FACTORY_API_KEY" not in session.launch_env()


@pytest.mark.parametrize(
    ("signed_in", "status", "exit_code", "after"),
    [
        (True, "failed", 130, "done"),
        (True, "done", 0, "done"),
        (True, "failed", None, "failed"),
        (False, "failed", 130, "failed"),
        (False, "done", 0, "sign_in_failed"),
    ],
)
async def test_the_sign_in_file_tells_how_the_login_ended(
    world: _World, signed_in: bool, status: Any, exit_code: int | None, after: str
) -> None:
    """The user leaves Droid with Ctrl+C, so only the file of the account counts, and Droid does not start again."""
    account, _ = _add("bob", signed_in=signed_in)
    session = host_login._Session(f"{DROID}@{account}")
    session.status, session.exit_code = status, exit_code
    provider: Any = SimpleNamespace(provider_id=DROID)
    if after == "sign_in_failed":
        with pytest.raises(host_login.LoginError, match="sign_in_failed"):
            await host_login._check_terminal(session, provider)
        return
    await host_login._check_terminal(session, provider)
    assert session.status == after


async def test_the_login_terminal_opens_droid_on_the_accounts_folder(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command names the folder and drops a key that the user's shell files can set."""
    account, folder = _add("bob", signed_in=False)
    ran: list[tuple[dict[str, str], list[str]]] = []
    started: list[dict[str, str]] = []

    class _Probe:
        """The agent of the probe."""

        _binary = "/opt/droid"

        async def _start(self, _cwd: Path, env: dict[str, str]) -> None:
            """Note the environment.

            Args:
                _cwd: Unused.
                env: The added variables.
            """
            started.append(env)

        async def close(self) -> None:
            """End the probe."""

        def launch_env(self) -> dict[str, str]:
            """Return the agent's environment.

            Returns:
                The environment.
            """
            return {"PATH": "/usr/bin"}

        def launch_args(self) -> list[str]:
            """Return the agent's arguments.

            Returns:
                The arguments.
            """
            return ["exec", "--output-format", "acp"]

    async def run(_session: Any, env: dict[str, str], argv: list[str]) -> None:
        """Note the command.

        Args:
            _session: Unused.
            env: The environment.
            argv: The command.
        """
        ran.append((env, argv))

    monkeypatch.setattr(host_login, "IS_WINDOWS", False)
    monkeypatch.setattr(host_login, "_probe_class", lambda _provider: _Probe)
    monkeypatch.setattr(host_login, "_run_command", run)
    monkeypatch.setattr(host_login, "_program", lambda name, _env: name)
    provider: Any = SimpleNamespace(provider_id=DROID, label="Droid")
    await host_login._start_agent_terminal(host_login._Session(f"{DROID}@{account}"), provider)
    await host_login._start_agent_terminal(host_login._Session(DROID), provider)
    variable = {"FACTORY_HOME_OVERRIDE": str(folder)}
    assert started == [variable, {}]
    assert ran[0][0]["FACTORY_HOME_OVERRIDE"] == str(folder)
    assert ran[0][1] == ["/usr/bin/env", "-u", "FACTORY_API_KEY", f"FACTORY_HOME_OVERRIDE={folder}", "/opt/droid"]
    assert "FACTORY_HOME_OVERRIDE" not in ran[1][0]
    assert ran[1][1] == ["/opt/droid"]


def test_the_profile_of_a_turn_opens_only_the_folder_of_its_account(world: _World, tmp_path: Path) -> None:
    """The rules name the folder of the chosen account, and no other account and not the user's own folder."""
    account, folder = _add("bob")
    _, other = _add("cy")
    for name in ("work", "temp"):
        (tmp_path / name).mkdir()
    profile = cli_sandbox.turn_profile(
        DROID,
        tmp_path / "droid",
        workspace=tmp_path / "work",
        temp=tmp_path / "temp",
        env=cli_accounts.folder_env(DROID, account),
        port=9,
    )
    allowed = [line for line in profile.splitlines() if line.startswith("(allow")]
    own = str(folder.resolve() / ".factory")
    assert any("file-read" in line and own in line for line in allowed)
    assert any("file-write" in line and own in line for line in allowed)
    assert not any(str(other.resolve()) in line for line in allowed)
    assert not any(str(world.home.resolve() / ".factory") in line for line in allowed)
