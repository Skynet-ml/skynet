"""Tests of the plan usage that Skynet reads with a CLI's saved key: invented sign-ins, no vendor, no Keychain."""

from __future__ import annotations

import base64
import json
import logging
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.local import mac_credentials, plan_usage, plan_usage_keys, provider_usage
from core.local.chat_providers.provider_choices import OWN_PLAN_AGENT_IDS

SECRET = "invented-token-of-the-user"
OTHER = "another-invented-token"
RESET = "2027-01-31T00:00:00+00:00"
RESET_SECONDS = 1801353600
IDS = ("acp:autohand", "acp:bob", "acp:kimchi", "acp:nova", "acp:stakpak")
KEY_ENV = {
    "acp:autohand": "AUTOHAND_API_KEY",
    "acp:bob": "BOB_API_KEY",
    "acp:kimchi": "KIMCHI_API_KEY",
    "acp:nova": "COMPASS_API_KEY",
    "acp:stakpak": "STAKPAK_API_KEY",
}
BOB = "https://api.us-east.bob.ibm.com"
BOB_TEAM = {"id": "t/1", "name": "Core"}
BOB_INSTANCE = {"instance_id": "i1", "user_id": "u1", "refresh_at": RESET_SECONDS, "teams": [BOB_TEAM]}
KIMCHI = "https://llm.kimchi.dev"
KIMCHI_CREDITS = {"serverless": True, "remaining": "$12.50"}
KIMCHI_BUDGET: dict[str, Any] = {
    "period": {"startTime": "2026-12-31T00:00:00Z", "endTime": "2027-01-31T00:00:00Z"},
    "budgets": [
        {"scope": "USER", "scopeId": "u", "budgetLimitUsd": "100", "totalSpendUsd": "25"},
        {"scope": "API_KEY", "scopeId": "k", "budgetLimitUsd": "10", "totalSpendUsd": "4"},
        {"scope": "TEAM_POOLED", "scopeId": "t", "budgetLimitUsd": "0", "totalSpendUsd": "9"},
    ],
}
NOVA = "https://api.compassap.ai/api/ai/usage/quota"
STAKPAK = "https://apiv2.stakpak.dev"
AUTOHAND = "https://api.autohand.ai/v1/auth/me"


class Vendor:
    """A fake of every vendor and of the ``security`` program."""

    def __init__(self) -> None:
        """Start with no answer and an empty Keychain."""
        self.answers: dict[str, Any] = {}
        self.status = 200
        self.error: Exception | None = None
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.keychain: dict[tuple[str, str], str] = {}
        self.keychain_failure: int | Exception | None = None
        self.keychain_calls: list[list[str]] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        """Answer one request.

        Args:
            url: The address.
            kwargs: The request options.

        Returns:
            A streamed answer; 404 for an unknown address.
        """
        signed = kwargs["auth"](requests.Request("GET", url).prepare())
        self.calls.append((url, dict(signed.headers), kwargs))
        if self.error:
            raise self.error
        answer = self.answers.get(url)
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        status = self.status if url in self.answers else 404
        response = SimpleNamespace(status_code=status, iter_content=lambda _size: [body])

        class _Open:
            """The context manager of the answer."""

            def __enter__(self) -> Any:
                """Return the answer."""
                return response

            def __exit__(self, *_args: object) -> None:
                """Close nothing."""

        return _Open()

    def security(self, argv: list[str], **kwargs: Any) -> Any:
        """Answer one Keychain read.

        Args:
            argv: The command.
            kwargs: The process options.

        Returns:
            The finished process.
        """
        self.keychain_calls.append(argv)
        assert argv[:2] == ["/usr/bin/security", "find-generic-password"]
        assert kwargs["timeout"] > 0
        if isinstance(self.keychain_failure, Exception):
            raise self.keychain_failure
        if self.keychain_failure:
            return SimpleNamespace(returncode=self.keychain_failure, stdout="")
        value = self.keychain.get((argv[argv.index("-s") + 1], argv[argv.index("-a") + 1]))
        return SimpleNamespace(returncode=0 if value else 44, stdout=f"{value}\n" if value else "")


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give each test an empty home and an empty environment."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setattr(plan_usage, "_provider_env", lambda _id: {"HOME": str(folder)})
    monkeypatch.setattr(plan_usage_keys, "_provider_env", lambda _id: {"HOME": str(folder)})
    provider_usage.clear_cache()
    return folder


@pytest.fixture(autouse=True)
def vendor(monkeypatch: pytest.MonkeyPatch) -> Vendor:
    """Replace the network and the Keychain in each test."""
    fake = Vendor()
    monkeypatch.setattr(plan_usage_keys.requests, "get", fake.get)
    monkeypatch.setattr(mac_credentials.subprocess, "run", fake.security)
    return fake


@pytest.fixture
def env(home: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Return a function that sets the CLI's own environment."""

    def _env(**values: str) -> None:
        """Set the values next to the home folder."""
        monkeypatch.setattr(plan_usage_keys, "_provider_env", lambda _id: {"HOME": str(home), **values})

    return _env


def read(provider_id: str) -> dict[str, Any]:
    """Read one provider as the Usage tab does after the user's allow.

    Args:
        provider_id: The provider id.

    Returns:
        The quota.
    """
    reader = plan_usage.reader(provider_id, plan_usage_keys.READERS)
    assert reader is not None
    return reader()


def save(path: Path, content: Any) -> Path:
    """Write a file of a CLI.

    Args:
        path: The file.
        content: A text, or JSON data.

    Returns:
        The file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def answer_all(vendor: Vendor) -> None:
    """Let every vendor give a good answer.

    Args:
        vendor: The fake vendor.
    """
    window = {"used": 10, "remaining": 30, "limit": 40, "resetAt": RESET}
    quota = {"available": True, "window5h": window, "window24h": window, "week": window, "month": None}
    vendor.answers = {
        f"{BOB}/admin/v1/profile": {"instances": [BOB_INSTANCE]},
        f"{BOB}/admin/v1/teams/t%2F1/users/u1": {"usage": 5, "budget_limit": 20},
        f"{KIMCHI}/v1/credits": KIMCHI_CREDITS,
        f"{KIMCHI}/v1/budget": KIMCHI_BUDGET,
        NOVA: {"allowed": True, "monthlyAmountUsagePercentage": 40, "monthlyAmountResetAt": RESET, "quota": {}},
        f"{STAKPAK}/v1/account": {"username": "someone", "scope": {"name": "team a"}},
        f"{STAKPAK}/v2/team%20a/billing": {"features": {"credits": {"balance": 7.5}}},
        AUTOHAND: {"entitlement": {"tier": "pro", "quota": quota}},
    }


def windows(quota: dict[str, Any]) -> list[tuple[str, float, str | None]]:
    """Shorten the windows of a quota.

    Args:
        quota: The quota.

    Returns:
        The name, used percent and reset time of each window.
    """
    return [(entry["window"], entry["used_percent"], entry["resets_at"]) for entry in quota["windows"]]


def limits(quota: dict[str, Any]) -> list[tuple[str, float]]:
    """Shorten the named limits of a quota.

    Args:
        quota: The quota.

    Returns:
        The name and used percent of each limit.
    """
    return [(entry["name"], entry["used_percent"]) for entry in quota["models"]]


def bob_store(home: Path, vendor: Vendor, tokens: Any, *, keychain: bool = True) -> Path:
    """Write Bob's encrypted store.

    Args:
        home: The home folder.
        vendor: The fake with the Keychain.
        tokens: The saved tokens.
        keychain: Whether the key is in the Keychain.

    Returns:
        The file.
    """
    key = bytes(range(32)) if keychain else plan_usage_keys._bob_file_key(home)
    if keychain:
        vendor.keychain["IBM Bob", "__encryption_key__"] = base64.b64encode(key).decode()
    iv = bytes(16)
    sealed = AESGCM(key).encrypt(iv, json.dumps({f"bob.auth.tokens-{BOB}": json.dumps(tokens)}).encode(), None)
    name = "kr_secrets.enc" if keychain else "secrets.enc"
    return save(home / ".bob/settings" / name, f"{iv.hex()}:{sealed[-16:].hex()}:{sealed[:-16].hex()}")


def test_every_reader_needs_the_users_allow(vendor: Vendor, env: Callable[..., None]) -> None:
    """Each id is known, asks for the allow first, and reads nothing before it."""
    env(**dict.fromkeys(KEY_ENV.values(), SECRET))
    assert set(plan_usage_keys.READERS) == set(IDS)
    for provider_id in IDS:
        assert provider_id.removeprefix("acp:") in OWN_PLAN_AGENT_IDS
        assert provider_usage.quota(provider_id, set())["status"] == "needs_access"
    assert vendor.calls == vendor.keychain_calls == []


@pytest.mark.parametrize("provider_id", IDS)
def test_no_sign_in(vendor: Vendor, provider_id: str) -> None:
    """A CLI with no sign-in asks for one, and no vendor gets a request."""
    assert read(provider_id)["status"] == "reconnect"
    assert vendor.calls == []


@pytest.mark.parametrize("provider_id", IDS)
def test_requests_are_safe(vendor: Vendor, env: Callable[..., None], provider_id: str) -> None:
    """A good read follows no redirect, has a time limit and sends the key only to the vendor's https host."""
    env(**{KEY_ENV[provider_id]: SECRET})
    answer_all(vendor)
    assert read(provider_id)["status"] == "ok"
    for url, headers, options in vendor.calls:
        assert url.startswith((BOB, KIMCHI, NOVA, STAKPAK, AUTOHAND))
        assert SECRET in " ".join(headers.values())
        assert SECRET not in url
        assert options["allow_redirects"] is False
        assert 0 < options["timeout"] <= 10


@pytest.mark.parametrize("provider_id", IDS)
@pytest.mark.parametrize("status", [301, 401, 403, 429, 500])
def test_refused(vendor: Vendor, env: Callable[..., None], provider_id: str, status: int) -> None:
    """A refused sign-in, a redirect or a vendor failure gives no number."""
    env(**{KEY_ENV[provider_id]: SECRET})
    answer_all(vendor)
    vendor.status = status
    assert read(provider_id)["status"] == "unavailable"
    assert len(vendor.calls) == 1


@pytest.mark.parametrize("provider_id", IDS)
@pytest.mark.parametrize("body", [b"no json", b"[]", b"{}", b"x" * 300_000, b"9" * 5000])
def test_bad_answer(vendor: Vendor, env: Callable[..., None], provider_id: str, body: bytes) -> None:
    """An answer of another format gives no number."""
    env(**{KEY_ENV[provider_id]: SECRET})
    answer_all(vendor)
    vendor.answers = dict.fromkeys(vendor.answers, body)
    assert read(provider_id)["status"] == "unavailable"


@pytest.mark.parametrize("provider_id", IDS)
def test_nothing_private_in_a_log(
    vendor: Vendor, env: Callable[..., None], caplog: pytest.LogCaptureFixture, provider_id: str
) -> None:
    """A failed call, also one whose error holds the key, leaves no trace of it."""
    caplog.set_level(logging.DEBUG)
    env(**{KEY_ENV[provider_id]: SECRET})
    vendor.error = requests.ConnectionError(SECRET)
    quota = read(provider_id)
    assert quota["status"] == "unavailable"
    assert SECRET not in caplog.text + json.dumps(quota)


@pytest.mark.parametrize("failure", [128, subprocess.TimeoutExpired("security", 1, output=SECRET)])
@pytest.mark.parametrize("provider_id", ["acp:bob", "acp:nova"])
def test_keychain_refused(
    home: Path,
    vendor: Vendor,
    caplog: pytest.LogCaptureFixture,
    provider_id: str,
    failure: int | Exception,
) -> None:
    """A refused or slow Keychain read gives no number, also when a file store is there."""
    bob_store(home, vendor, {"token": SECRET, "expiresAt": time.time() + 900}, keychain=False)
    vendor.keychain_failure = failure
    assert read(provider_id)["status"] == "unavailable"
    assert vendor.calls == []
    assert SECRET not in caplog.text


def test_only_the_named_keychain_items(home: Path, vendor: Vendor) -> None:
    """Bob and Nova read their one item, and no other CLI touches the Keychain."""
    bob_store(home, vendor, {"token": SECRET, "expiresAt": time.time() + 900})
    for provider_id in IDS:
        read(provider_id)
    asked = [(argv[argv.index("-s") + 1], argv[argv.index("-a") + 1]) for argv in vendor.keychain_calls]
    assert asked == [("IBM Bob", "__encryption_key__"), ("compass-cli", "compass-api-key")]


@pytest.mark.parametrize("keychain", [True, False])
def test_bob_saved_sign_in(home: Path, vendor: Vendor, keychain: bool) -> None:
    """Both of Bob's stores open; the file stays as it was, and the renewal token goes nowhere."""
    tokens = {"token": SECRET, "refreshToken": OTHER, "userId": "u1", "expiresAt": time.time() + 900}
    path = bob_store(home, vendor, tokens, keychain=keychain)
    before = path.read_bytes()
    answer_all(vendor)
    assert windows(read("acp:bob")) == [("month", 25.0, RESET)]
    assert path.read_bytes() == before
    assert OTHER not in str(vendor.calls)
    assert vendor.calls[0][1]["Authorization"] == f"Bearer {SECRET}"
    assert vendor.calls[1][1]["x-instance-id"] == "i1"
    assert vendor.calls[1][1]["x-team-id"] == "t/1"


@pytest.mark.parametrize("left", [-10, 30])
def test_bob_expired(home: Path, vendor: Vendor, left: int) -> None:
    """Bob stops using a token 60 seconds early, so an old one is not sent."""
    bob_store(home, vendor, {"token": SECRET, "refreshToken": OTHER, "expiresAt": time.time() + left})
    assert read("acp:bob")["status"] == "unavailable"
    assert vendor.calls == []


def test_bob_store_with_another_key(home: Path, vendor: Vendor) -> None:
    """A store that the key does not open gives no number."""
    bob_store(home, vendor, {"token": SECRET, "expiresAt": time.time() + 900})
    vendor.keychain["IBM Bob", "__encryption_key__"] = base64.b64encode(bytes(32)).decode()
    assert read("acp:bob")["status"] == "unavailable"


def test_bob_other_gateway(home: Path, vendor: Vendor, env: Callable[..., None]) -> None:
    """A gateway of the user, from the environment or the settings, gets no request and gives no number."""
    env(BOB_API_KEY=SECRET, BOB_GATEWAY_URL="https://bob.example.com")
    assert read("acp:bob")["status"] == "unavailable"
    env(BOB_API_KEY=SECRET)
    save(home / ".bob/settings/settings.json", {"gatewayUrl": "https://bob.example.com"})
    assert read("acp:bob")["status"] == "unavailable"
    assert vendor.calls == []


@pytest.mark.parametrize("domain", ["evil.example.com", "bob.ibm.com.evil.com", "x@bob.ibm.com", "bob.ibm.com:1"])
def test_bob_foreign_region(vendor: Vendor, env: Callable[..., None], domain: str) -> None:
    """A region host in the answer that is not Bob's gets no sign-in."""
    env(BOB_API_KEY=SECRET)
    vendor.answers = {f"{BOB}/admin/v1/profile": {"instances": [{**BOB_INSTANCE, "region_domain": domain}]}}
    assert read("acp:bob")["status"] == "unavailable"
    assert len(vendor.calls) == 1


def test_bob_keys(vendor: Vendor, env: Callable[..., None]) -> None:
    """An API key and a web token go in their own header form; two different keys are not usable."""
    answer_all(vendor)
    env(BOBSHELL_API_KEY=SECRET)
    read("acp:bob")
    assert vendor.calls[0][1]["Authorization"] == f"Apikey {SECRET}"
    token = f"a.{base64.urlsafe_b64encode(b'{}').decode()}.c"
    vendor.calls.clear()
    env(BOB_API_KEY=token)
    read("acp:bob")
    assert vendor.calls[0][1]["Authorization"] == f"Bearer {token}"
    env(BOB_API_KEY=SECRET, BOBSHELL_API_KEY=OTHER)
    assert read("acp:bob")["status"] == "unavailable"


def test_bob_teams(vendor: Vendor, env: Callable[..., None]) -> None:
    """Several teams give one named limit each; a team without a limit gives none."""
    env(BOB_API_KEY=SECRET)
    teams = [{"id": name, "name": name} for name in ("a", "b", "c")]
    vendor.answers = {
        f"{BOB}/admin/v1/profile": {
            "instances": [{**BOB_INSTANCE, "teams": teams, "region_domain": "eu-de.bob.ibm.com"}]
        }
    }
    region = "https://api.eu-de.bob.ibm.com/admin/v1/teams"
    vendor.answers |= {f"{region}/{name}/users/u1": {"usage": 5, "budget_limit": 10} for name in ("a", "b")}
    vendor.answers[f"{region}/c/users/u1"] = {"usage": 5, "budget_limit": None}
    assert limits(read("acp:bob")) == [("a monthly", 50.0), ("b monthly", 50.0)]
    vendor.answers[f"{BOB}/admin/v1/profile"] = {"instances": [{**BOB_INSTANCE, "teams": []}]}
    assert read("acp:bob")["status"] == "none"
    vendor.answers[f"{BOB}/admin/v1/profile"] = {"instances": [{**BOB_INSTANCE, "teams": teams * 4}]}
    assert read("acp:bob")["status"] == "unavailable"


def test_kimchi_balance_and_budget(vendor: Vendor, env: Callable[..., None]) -> None:
    """Kimchi shows its credit and the budget that is closest to its limit."""
    env(KIMCHI_API_KEY=SECRET)
    answer_all(vendor)
    quota = read("acp:kimchi")
    assert windows(quota) == [("month", 40.0, RESET)]
    assert (quota["balance"]["amount"], quota["balance"]["unit"]) == (12.5, "usd")


@pytest.mark.parametrize(
    ("credits", "status"),
    [
        ({"serverless": False, "remaining": 5}, "none"),
        ({"serverless": True, "remaining": None}, "none"),
        ({"serverless": True, "remaining": 0}, "ok"),
        ({"serverless": True, "remaining": -1}, "unavailable"),
        ({"serverless": True, "remaining": "much"}, "unavailable"),
        ({"message": "hello"}, "unavailable"),
    ],
)
def test_kimchi_credits(vendor: Vendor, env: Callable[..., None], credits: dict[str, Any], status: str) -> None:
    """A missing balance is not a zero, and a strange one is not a guess; no budget (404) is an answer."""
    env(KIMCHI_API_KEY=SECRET)
    vendor.answers = {f"{KIMCHI}/v1/credits": credits}
    assert read("acp:kimchi")["status"] == status


@pytest.mark.parametrize("change", [{"scope": "OTHER"}, {"budgetLimitUsd": ""}, {"totalSpendUsd": None}])
def test_kimchi_bad_budget(vendor: Vendor, env: Callable[..., None], change: dict[str, Any]) -> None:
    """One budget of another format makes the whole answer unusable."""
    env(KIMCHI_API_KEY=SECRET)
    answer_all(vendor)
    vendor.answers[f"{KIMCHI}/v1/budget"] = {
        **KIMCHI_BUDGET,
        "budgets": [{**KIMCHI_BUDGET["budgets"][0], **change}],
    }
    assert read("acp:kimchi")["status"] == "unavailable"


def test_kimchi_saved_sign_ins(home: Path, vendor: Vendor, env: Callable[..., None], tmp_path: Path) -> None:
    """The config key wins over the harness login, which an environment folder can move."""
    answer_all(vendor)
    login = {"type": "oauth", "access": SECRET, "refresh": OTHER, "orgId": "org", "expires": 1}
    save(home / ".config/kimchi/harness/auth.json", {"kimchi-dev": login})
    read("acp:kimchi")
    assert vendor.calls[0][1]["Authorization"] == f"Bearer {SECRET}"
    assert vendor.calls[0][1]["X-CastAi-Organization-Id"] == "org"
    assert OTHER not in str(vendor.calls)
    save(tmp_path / "agent/auth.json", {"kimchi-dev": {"type": "api_key", "key": "moved"}})
    env(KIMCHI_CODING_AGENT_DIR=str(tmp_path / "agent"))
    vendor.calls.clear()
    read("acp:kimchi")
    assert vendor.calls[0][1]["Authorization"] == "Bearer moved"
    save(home / ".config/kimchi/config.json", {"apiKey": "from-config"})
    vendor.calls.clear()
    read("acp:kimchi")
    assert vendor.calls[0][1]["Authorization"] == "Bearer from-config"


def test_kimchi_ignores_the_repository(
    home: Path, vendor: Vendor, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Kimchi config in the user's repository gives neither a key nor a host."""
    repository = tmp_path / "repository"
    config = {"apiKey": OTHER, "llmEndpoint": "https://evil.example.com"}
    for name in (".kimchi/config.json", ".config/kimchi/config.json", "config.json"):
        save(repository / name, config)
    monkeypatch.chdir(repository)
    assert read("acp:kimchi")["status"] == "reconnect"
    save(home / ".config/kimchi/config.json", {"apiKey": SECRET})
    answer_all(vendor)
    assert read("acp:kimchi")["status"] == "ok"
    assert OTHER not in str(vendor.calls)


@pytest.mark.parametrize(
    ("values", "host"),
    [
        ({"KIMCHI_REGION": "eu"}, "https://llm.eu.kimchi.dev"),
        ({"KIMCHI_BASE_URL": f"{KIMCHI}/openai/v1/"}, KIMCHI),
        ({"KIMCHI_BASE_URL": "nonsense"}, KIMCHI),
        ({"KIMCHI_REGION": "self-hosted"}, None),
        ({"KIMCHI_BASE_URL": "https://llm.kimchi.dev.evil.com"}, None),
        ({"KIMCHI_BASE_URL": "http://llm.kimchi.dev"}, None),
    ],
)
def test_kimchi_hosts(vendor: Vendor, env: Callable[..., None], values: dict[str, str], host: str | None) -> None:
    """Only Kimchi's two own https hosts get the key."""
    env(KIMCHI_API_KEY=SECRET, **values)
    assert read("acp:kimchi")["status"] == "unavailable"
    assert [call[0] for call in vendor.calls] == ([f"{host}/v1/credits"] if host else [])


def test_nova_keychain_first(vendor: Vendor, env: Callable[..., None]) -> None:
    """Nova's Keychain key wins over the environment."""
    vendor.keychain["compass-cli", "compass-api-key"] = SECRET
    env(COMPASS_API_KEY=OTHER)
    answer_all(vendor)
    assert windows(read("acp:nova")) == [("month", 40.0, RESET)]
    assert vendor.calls[0][1]["X-API-Key"] == SECRET


@pytest.mark.parametrize("folder", [".nova", ".compass"])
def test_nova_file_store(home: Path, vendor: Vendor, folder: str) -> None:
    """A key that is only in Nova's own encrypted file is not readable, which is not the same as signed out."""
    save(home / folder / "credentials.enc", "sealed")
    assert read("acp:nova")["status"] == "unavailable"
    assert vendor.calls == []


def test_nova_project_key(vendor: Vendor, env: Callable[..., None]) -> None:
    """A key of the kind with which Nova reads no usage is not sent."""
    env(COMPASS_API_KEY=f"ncp1_{SECRET}")
    assert read("acp:nova")["status"] == "unavailable"
    assert vendor.calls == []


@pytest.mark.parametrize(
    "quota",
    [
        {"limits": {"generalLimit": 200}, "remainingGeneral": 150, "windowSeconds": 18000, "quotaResetAt": RESET},
        {"general_limit": 200, "general_remaining": 150, "window_seconds": 18000, "quota_reset_at": RESET},
        {"limits": {"generalLimit": 200}, "usage": {"totalTokens": 50}, "windowSeconds": 18000, "windowEnd": RESET},
    ],
)
def test_nova_token_window(vendor: Vendor, env: Callable[..., None], quota: dict[str, Any]) -> None:
    """Both field styles give the token window with its own length."""
    env(COMPASS_API_KEY=SECRET)
    vendor.answers = {NOVA: {"allowed": True, "quota": quota}}
    found = read("acp:nova")
    assert limits(found) == [("5h session", 25.0)]
    assert found["models"][0]["resets_at"] == RESET


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ({"allowed": True, "quota": {"tier": "free"}}, "none"),
        ({"allowed": True}, "unavailable"),
        ({"allowed": "yes", "monthlyAmountUsagePercentage": 5}, "unavailable"),
        ({"allowed": True, "monthlyAmountUsagePercentage": "5"}, "unavailable"),
        ({"allowed": True, "success": False, "monthlyAmountUsagePercentage": 5}, "unavailable"),
    ],
)
def test_nova_other_answers(vendor: Vendor, env: Callable[..., None], answer: dict[str, Any], status: str) -> None:
    """A plan without a limit has nothing to show, and a strange answer gives no number."""
    env(COMPASS_API_KEY=SECRET)
    vendor.answers = {NOVA: answer}
    assert read("acp:nova")["status"] == status


@pytest.mark.parametrize(
    ("config", "values", "key"),
    [
        ('[profiles.default]\napi_key = "own"\n[profiles.all]\napi_key = "shared"', {}, "own"),
        ('[profiles.default]\nmodel = "m"\n[profiles.all]\napi_key = "shared"', {}, "shared"),
        ('[profiles.work]\napi_key = "work"', {"STAKPAK_PROFILE": "work"}, "work"),
        ('[profiles.default]\napi_key = "own"', {"STAKPAK_API_KEY": "env"}, "env"),
        ('[profiles.default.providers.stakpak.auth]\ntype = "api"\nkey = "provider"', {}, "provider"),
    ],
)
def test_stakpak_keys(
    home: Path, vendor: Vendor, env: Callable[..., None], config: str, values: dict[str, str], key: str
) -> None:
    """Stakpak's key comes from the place that Stakpak itself uses."""
    save(home / ".stakpak/config.toml", config)
    env(**values)
    answer_all(vendor)
    quota = read("acp:stakpak")
    assert (quota["balance"]["amount"], quota["balance"]["unit"]) == (7.5, "usd")
    assert {call[1]["Authorization"] for call in vendor.calls} == {f"Bearer {key}"}


def test_stakpak_older_file(home: Path, vendor: Vendor) -> None:
    """The older sign-in file still works."""
    save(home / ".stakpak/auth.toml", f'[all.stakpak]\ntype = "api"\nkey = "{SECRET}"')
    answer_all(vendor)
    assert read("acp:stakpak")["status"] == "ok"


def test_stakpak_other_endpoint(home: Path, vendor: Vendor, env: Callable[..., None]) -> None:
    """A Stakpak endpoint of the user, also one from the shared profile, gets no request."""
    save(home / ".stakpak/config.toml", '[profiles.all]\napi_key = "k"\napi_endpoint = "https://own.example.com"')
    assert read("acp:stakpak")["status"] == "unavailable"
    env(STAKPAK_API_KEY=SECRET, STAKPAK_API_ENDPOINT="http://apiv2.stakpak.dev")
    assert read("acp:stakpak")["status"] == "unavailable"
    assert vendor.calls == []


@pytest.mark.parametrize(
    ("features", "status"),
    [
        ({}, "none"),
        ({"credits": {"balance": None}}, "none"),
        ({"credits": {"balance": 0}}, "ok"),
        ({"credits": {"balance": "7"}}, "unavailable"),
        (None, "unavailable"),
    ],
)
def test_stakpak_billing(vendor: Vendor, env: Callable[..., None], features: Any, status: str) -> None:
    """A missing balance is not a zero."""
    env(STAKPAK_API_KEY=SECRET)
    answer_all(vendor)
    vendor.answers[f"{STAKPAK}/v2/team%20a/billing"] = {"features": features}
    assert read("acp:stakpak")["status"] == status


@pytest.mark.parametrize("name", ["..", ".", ""])
def test_stakpak_account_name(vendor: Vendor, env: Callable[..., None], name: str) -> None:
    """An account name that would change the address is not used."""
    env(STAKPAK_API_KEY=SECRET)
    vendor.answers = {f"{STAKPAK}/v1/account": {"username": name}}
    assert read("acp:stakpak")["status"] == "unavailable"
    assert len(vendor.calls) == 1


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("config.json", json.dumps({"auth": {"token": SECRET}, "api": {"accountId": "acc"}})),
        ("config.toml", f'[auth]\ntoken = "{SECRET}"\n[api]\naccountId = "acc"'),
        ("config.yaml", f"auth:\n  token: {SECRET}\napi:\n  accountId: acc\n"),
    ],
)
def test_autohand_windows(home: Path, vendor: Vendor, name: str, text: str) -> None:
    """Each config format gives the session, and the plan shows all its windows."""
    save(home / ".autohand" / name, text)
    answer_all(vendor)
    quota = read("acp:autohand")
    assert windows(quota) == [("5h", 25.0, RESET), ("7d", 25.0, RESET)]
    assert limits(quota) == [("24h session", 25.0)]
    headers = vendor.calls[0][1]
    assert headers["Cookie"] == f"auth_session={SECRET}"
    assert headers["X-Autohand-Account-Id"] == "acc"


@pytest.mark.parametrize(
    ("token", "expires", "status"),
    [
        (SECRET, "2020-01-01T00:00:00Z", "unavailable"),
        (SECRET, 1_500_000_000_000, "unavailable"),
        (SECRET, "2099-01-01T00:00:00Z", "ok"),
        (SECRET, None, "ok"),
        (f"ahc_{SECRET}", "2020-01-01T00:00:00Z", "ok"),
    ],
)
def test_autohand_expiry(home: Path, vendor: Vendor, token: str, expires: Any, status: str) -> None:
    """Autohand's own rule decides whether a session is over; an old one is not sent."""
    save(home / ".autohand/config.json", {"auth": {"token": token, "expiresAt": expires}})
    answer_all(vendor)
    assert read("acp:autohand")["status"] == status
    assert bool(vendor.calls) is (status == "ok")


@pytest.mark.parametrize(
    ("cloud", "values", "key"),
    [
        ({"apiKey": "plan"}, {}, "plan"),
        ({"apiKey": "replace-me"}, {}, "login"),
        ({"apiKey": "plan", "plan": "local"}, {}, "login"),
        ({"authMode": "account", "accountToken": "older"}, {}, "login"),
        ({"authMode": "account"}, {"AUTOHAND_API_KEY": "env"}, "env"),
        ({}, {"AUTOHAND_API_KEY": "env"}, "login"),
        ({"apiKey": "plan", "baseUrl": "https://own.example.com/v1"}, {}, None),
    ],
)
def test_autohand_tokens(
    home: Path, vendor: Vendor, env: Callable[..., None], cloud: dict[str, Any], values: dict[str, str], key: str | None
) -> None:
    """The token is the one whose plan Autohand reports; a key for another host goes nowhere."""
    save(home / ".autohand/config.json", {"provider": "autohandai", "auth": {"token": "login"}, "autohandai": cloud})
    env(**values)
    answer_all(vendor)
    assert read("acp:autohand")["status"] == ("ok" if key else "unavailable")
    assert [call[1]["Authorization"] for call in vendor.calls] == ([f"Bearer {key}"] if key else [])


def test_autohand_places(vendor: Vendor, env: Callable[..., None], tmp_path: Path) -> None:
    """The environment moves the config; another service address gets no request."""
    answer_all(vendor)
    save(tmp_path / "moved/config.json", {"auth": {"token": SECRET}})
    env(AUTOHAND_HOME=str(tmp_path / "moved"))
    assert read("acp:autohand")["status"] == "ok"
    env(AUTOHAND_CONFIG=str(tmp_path / "moved/config.json"))
    assert read("acp:autohand")["status"] == "ok"
    vendor.calls.clear()
    env(AUTOHAND_CONFIG="config.json")
    assert read("acp:autohand")["status"] == "unavailable"
    env(AUTOHAND_API_KEY=SECRET, AUTOHAND_AUTH_API_URL="https://api.autohand.ai.evil.com/v1/auth")
    assert read("acp:autohand")["status"] == "unavailable"
    assert vendor.calls == []


@pytest.mark.parametrize(
    ("quota", "status"),
    [
        (None, "none"),
        ({"available": False, "window5h": None, "week": None}, "unavailable"),
        ({"available": True, "window5h": None, "week": None}, "unavailable"),
        ({"available": True, "window5h": {"used": 1}, "week": {"used": 1}}, "unavailable"),
    ],
)
def test_autohand_other_answers(vendor: Vendor, env: Callable[..., None], quota: Any, status: str) -> None:
    """A plan without a quota has nothing to show; an incomplete quota gives no number."""
    env(AUTOHAND_API_KEY=SECRET)
    vendor.answers = {AUTOHAND: {"entitlement": {"tier": "free", "quota": quota}}}
    assert read("acp:autohand")["status"] == status


def test_autohand_limits_of_zero_and_none(vendor: Vendor, env: Callable[..., None]) -> None:
    """A limit of 0 is used up, and no limit gives no window."""
    env(AUTOHAND_API_KEY=SECRET)
    empty = {"used": 0, "remaining": 0, "limit": 0, "resetAt": None}
    free = {"used": 3, "remaining": None, "limit": None, "resetAt": None}
    quota = {"available": True, "window5h": empty, "week": free}
    vendor.answers = {AUTOHAND: {"entitlement": {"tier": "pro", "quota": quota}}}
    assert windows(read("acp:autohand")) == [("5h", 100.0, None)]
