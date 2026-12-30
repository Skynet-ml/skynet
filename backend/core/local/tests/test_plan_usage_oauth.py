"""Tests of the plan usage that needs a CLI's saved sign-in, with invented tokens and a fake ``requests``."""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from core.config import settings
from core.local import plan_usage, plan_usage_oauth, provider_usage

TOKEN = "invented-token"
RENEW = "invented-refresh-token"
RESET = "2027-01-31T00:00:00+00:00"
RESET_MS = 1_801_353_600_000
IDS = sorted(plan_usage_oauth.READERS)
# Kilo also has a balance that needs no sign-in file, so a failed read shows as ``partial``.
STATUS_KEY = {"acp:kilo": "partial"}
FILES = {
    "acp:cline": ".cline/data/settings/providers.json",
    "acp:kilo": ".local/share/kilo/auth.json",
    "acp:kimi-code": ".kimi-code/credentials/kimi-code.json",
    "acp:qwen-code": ".qwen/subscription_credentials.json",
}
HOSTS = {
    "acp:cline": "api.cline.bot",
    "acp:kilo": "api.kilo.ai",
    "acp:kimi-code": "api.kimi.com",
    "acp:qwen-code": "api.qwen.ai",
}


class _Response:
    """A streamed answer of the fake service."""

    def __init__(self, body: Any, status: int = 200) -> None:
        """Keep the answer; a text is sent as it is, and any other value as JSON."""
        self.status_code = status
        self._body = (body if isinstance(body, str) else json.dumps(body)).encode()

    def __enter__(self) -> _Response:
        """Open the answer."""
        return self

    def __exit__(self, *_args: object) -> None:
        """Close the answer."""

    def iter_content(self, size: int) -> Iterator[bytes]:
        """Give the body in parts."""
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


def _headers(request: requests.PreparedRequest) -> Any:
    """Return the headers of a request; the type allows none before the request is prepared."""
    assert request.headers is not None
    return request.headers


class _Service:
    """The fake ``requests.get``: an answer per path, and a record of each signed request."""

    def __init__(self) -> None:
        """Start with no answers."""
        self.answers: dict[str, Any] = {}
        self.error: Exception | None = None
        self.sent: list[requests.PreparedRequest] = []

    def get(self, url: str, *, auth: Callable[..., Any], timeout: float, allow_redirects: bool, **rest: Any) -> Any:
        """Answer one request."""
        assert allow_redirects is False
        assert 0 < timeout <= 10
        request = requests.Request("GET", url, params=rest.get("params"), headers=rest.get("headers")).prepare()
        self.sent.append(auth(request))
        if self.error:
            raise self.error
        answer = self.answers.get(urlsplit(url).path, _Response("no", 404))
        return answer if isinstance(answer, _Response) else _Response(answer)

    @property
    def tokens(self) -> set[str]:
        """Return the bearer tokens that were sent."""
        return {str(_headers(request)["Authorization"]).removeprefix("Bearer ") for request in self.sent}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give each test an empty home, no value of the user, a state folder and a Kilo CLI with a balance."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setattr(plan_usage, "cli_env", lambda: {"HOME": str(folder)})
    monkeypatch.setattr(plan_usage.cli_settings, "user_env", lambda _id: {})
    monkeypatch.setattr(plan_usage.cli_settings, "keys_env", lambda _id: {})
    monkeypatch.setattr(plan_usage, "_kilo", lambda _id: plan_usage._quota(balance=plan_usage._balance(12.5, "usd")))
    monkeypatch.setitem(plan_usage.READERS, "acp:kilo", plan_usage._kilo)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    provider_usage.clear_cache()
    return folder


@pytest.fixture(autouse=True)
def service(monkeypatch: pytest.MonkeyPatch) -> _Service:
    """Replace ``requests.get``, so no test reaches a vendor."""
    fake = _Service()
    monkeypatch.setattr(plan_usage_oauth.requests, "get", fake.get)
    return fake


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Return the values that the user saved for the CLI; a test can add to them."""
    values: dict[str, str] = {}
    monkeypatch.setattr(plan_usage.cli_settings, "user_env", lambda _id: values)
    return values


def _sign_in(provider_id: str, ends_in: float = 3600, token: str = TOKEN) -> dict[str, Any]:
    """Return a sign-in file whose token ends in some seconds; Kilo's CLI does not check the end."""
    ends = time.time() + ends_in
    return {
        "acp:cline": {
            "providers": {
                "cline": {
                    "settings": {"auth": {"accessToken": token, "refreshToken": RENEW, "expiresAt": int(ends * 1000)}}
                }
            }
        },
        "acp:kilo": {"kilo": {"type": "oauth", "access": token, "refresh": RENEW, "expires": 0}},
        "acp:kimi-code": {"access_token": token, "refresh_token": RENEW, "expires_at": int(ends)},
        "acp:qwen-code": {
            "revision": 1,
            "baseUrl": "https://auth.qwen.ai",
            "clientId": "qwen-code-cli",
            "tokens": {"access_token": token, "refresh_token": RENEW, "expiresAt": int(ends * 1000)},
        },
    }[provider_id]


def _save(home: Path, provider_id: str, content: Any = None) -> Path:
    """Write a CLI's sign-in file; a text is written as it is."""
    path = home / FILES[provider_id]
    path.parent.mkdir(parents=True, exist_ok=True)
    content = _sign_in(provider_id) if content is None else content
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def _answers() -> dict[str, Any]:
    """Return a good answer of every service."""
    return {
        "/coding/v1/usages": {
            "usages": {
                "limit_5h": {"used_ratio": 0.25, "reset_time": "2027-01-31T00:00:00Z"},
                "limit_7d": {"used_ratio": "0.5"},
                "limit_month_total": {"used_ratio": 0.75},
                "limit_month_code": {"used_ratio": 0.1},
            },
            "boosterWallet": {
                "balance": {"type": "BOOSTER", "amount": "2000000000", "amountLeft": "1234000000"},
                "monthlyUsed": {"priceInCents": 5, "currency": "USD"},
            },
        },
        "/api/v1/users/me": {"success": True, "data": {"id": "user/1", "email": "dev@example.com"}},
        "/api/v1/users/user%2F1/balance": {"success": True, "data": {"balance": 12_340_000}},
        "/api/v1/users/me/plan/usage-limits": {
            "success": True,
            "data": {
                "limits": [
                    {"type": "five_hour", "percentUsed": 10, "resetsAt": "2027-01-31T00:00:00Z"},
                    {"type": "weekly", "percentUsed": 20},
                    {"type": "monthly", "percentUsed": 30},
                    {"type": "yearly", "percentUsed": 40},
                ]
            },
        },
        "/api/trpc/kiloPass.getState": _kilo_pass(),
        "/api/v1/usage": {"status": "ACTIVE", "remainingPercent": 30, "resetAt": RESET_MS},
    }


def _kilo_pass(**changes: Any) -> list[dict[str, Any]]:
    """Return a Kilo Pass answer with some changed fields."""
    subscription = {
        "status": "active",
        "currentPeriodBaseCreditsUsd": 19,
        "currentPeriodBonusCreditsUsd": 1,
        "currentPeriodUsageUsd": 5,
        "nextBillingAt": "2027-01-31T00:00:00Z",
        **changes,
    }
    return [{"result": {"data": {"subscription": subscription}}}]


def _read(provider_id: str) -> dict[str, Any]:
    """Read one provider the way the Usage tab does after the user's allow."""
    provider_usage.clear_cache()
    return provider_usage.quota(provider_id, {provider_id})


def _status(provider_id: str) -> str | None:
    """Return the status of the part that needs the sign-in, and check that a failure gives no number."""
    quota = _read(provider_id)
    status = quota.get(STATUS_KEY.get(provider_id, "status"))
    if status != "ok":
        assert (quota["windows"], quota["models"]) == ([], [])
        assert ("balance" in quota) is (provider_id == "acp:kilo")
    return status


def _window(window: str, used: float, resets_at: str | None = None) -> dict[str, Any]:
    """Return one window as a quota holds it."""
    return {"window": window, "used_percent": used, "resets_at": resets_at}


def _usd(amount: float) -> dict[str, Any]:
    """Return a balance in dollars."""
    return {"amount": amount, "unit": "usd", "as_of": None}


# --- The rules of every reader ---


@pytest.mark.parametrize("provider_id", IDS)
def test_nothing_is_read_before_the_allow(
    provider_id: str, home: Path, service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the allow no sign-in file is opened and nothing is sent; the allow then reads at once."""
    path = _save(home, provider_id)
    service.answers = _answers()
    opened: list[Path] = []
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: opened.append(self) or read_bytes(self))

    before = provider_usage.quota(provider_id, provider_usage.allowed())
    assert before.get(STATUS_KEY.get(provider_id, "status")) == "needs_access"
    assert (opened, service.sent) == ([], [])

    assert provider_usage.allow(provider_id)
    after = provider_usage.quota(provider_id, provider_usage.allowed())
    assert after["status"] == "ok"
    assert after["windows"]
    assert "partial" not in after
    assert opened == [path]


def test_kilo_shows_its_balance_without_the_allow() -> None:
    """Only the Kilo Pass needs the allow."""
    quota = provider_usage.quota("acp:kilo", set())
    assert (quota["status"], quota["balance"], quota["partial"]) == ("ok", _usd(12.5), "needs_access")


@pytest.mark.parametrize("provider_id", IDS)
def test_the_token_goes_only_to_the_vendor_and_the_file_stays_the_same(
    provider_id: str, home: Path, service: _Service
) -> None:
    """The refresh token is never sent, and the sign-in is never written."""
    path = _save(home, provider_id)
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(home.rglob("*")))
    service.answers = _answers()
    assert _read(provider_id)["status"] == "ok"
    assert {(urlsplit(r.url).scheme, urlsplit(r.url).netloc) for r in service.sent} == {("https", HOSTS[provider_id])}
    assert service.tokens == {f"workos:{TOKEN}" if provider_id == "acp:cline" else TOKEN}
    assert not any(RENEW in f"{r.url}{r.headers}{r.body}" for r in service.sent)
    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(home.rglob("*"))) == before


@pytest.mark.parametrize("provider_id", IDS)
def test_no_sign_in(provider_id: str, home: Path, service: _Service) -> None:
    """Without a file, or with a file that has no token, the CLI is signed out."""
    assert _status(provider_id) == "reconnect"
    _save(home, provider_id, {})
    assert _status(provider_id) == "reconnect"
    assert service.sent == []


@pytest.mark.parametrize("content", ["no json", "[]", "[" * 200_000])
@pytest.mark.parametrize("provider_id", IDS)
def test_a_bad_sign_in_file(provider_id: str, content: str, home: Path, service: _Service) -> None:
    """A file that Skynet cannot read is a failure, not a sign-out."""
    _save(home, provider_id, content)
    assert _status(provider_id) == "unavailable"
    assert service.sent == []


@pytest.mark.parametrize(("provider_id", "margin"), [("acp:cline", 300), ("acp:kimi-code", 60), ("acp:qwen-code", 30)])
def test_an_old_token_is_not_sent(provider_id: str, margin: int, home: Path, service: _Service) -> None:
    """A token that the CLI itself would renew first is not sent; one with more time is."""
    service.answers = _answers()
    _save(home, provider_id, _sign_in(provider_id, margin - 5))
    assert _status(provider_id) == "unavailable"
    assert service.sent == []
    _save(home, provider_id, _sign_in(provider_id, margin + 60))
    assert _status(provider_id) == "ok"


@pytest.mark.parametrize(
    "answer",
    [
        _Response("{}", 401),
        _Response("{}", 403),
        _Response("{}", 302),
        _Response("{}", 500),
        _Response("no json"),
        _Response("[" * 200_000),
        _Response('"' + "x" * (300 * 1024) + '"'),
        _Response("[]"),
        _Response("null"),
        _Response("{}"),
    ],
    ids=["401", "403", "redirect", "500", "text", "deep", "long", "list", "null", "empty"],
)
@pytest.mark.parametrize("provider_id", IDS)
def test_a_refused_or_bad_answer(provider_id: str, answer: _Response, home: Path, service: _Service) -> None:
    """A refusal, a redirect and an unknown format give no number."""
    _save(home, provider_id)
    service.answers = dict.fromkeys(_answers(), answer)
    # Every field of Qwen's answer is optional, so an empty one is an account with no number.
    is_empty_qwen = provider_id == "acp:qwen-code" and answer._body == b"{}" and answer.status_code == 200
    assert _status(provider_id) == ("none" if is_empty_qwen else "unavailable")


@pytest.mark.parametrize("provider_id", IDS)
def test_a_failed_call_logs_no_secret(
    provider_id: str, home: Path, service: _Service, caplog: pytest.LogCaptureFixture
) -> None:
    """The log names only the kind of the error."""
    caplog.set_level(logging.DEBUG)
    _save(home, provider_id)
    service.error = requests.ConnectionError(f"{TOKEN} dev@example.com")
    assert _status(provider_id) == "unavailable"
    assert "ConnectionError" in caplog.text
    assert TOKEN not in caplog.text
    assert "dev@example.com" not in caplog.text


@pytest.mark.parametrize(
    ("provider_id", "name", "value"),
    [
        ("acp:kimi-code", "KIMI_CODE_BASE_URL", "https://proxy.example.com/v1"),
        ("acp:kimi-code", "KIMI_CODE_OAUTH_HOST", "https://auth.example.com"),
        ("acp:kimi-code", "KIMI_OAUTH_HOST", "https://auth.example.com"),
        ("acp:cline", "CLINE_API_BASE_URL", "https://api.cline.bot.example.com"),
        ("acp:cline", "CLINE_ENVIRONMENT", " Staging "),
        ("acp:cline", "CLINE_ENVIRONMENT_OVERRIDE", "local"),
        ("acp:kilo", "KILO_API_URL", "http://api.kilo.ai"),
    ],
)
def test_a_server_of_the_user_gets_no_token(
    provider_id: str, name: str, value: str, home: Path, service: _Service, env: dict[str, str]
) -> None:
    """The sign-in of another server is sent neither there nor to the vendor."""
    env[name] = value
    _save(home, provider_id)
    service.answers = _answers()
    assert _status(provider_id) == "unavailable"
    assert service.sent == []


@pytest.mark.parametrize(
    ("provider_id", "name", "path"),
    [
        ("acp:kimi-code", "KIMI_CODE_HOME", "credentials/kimi-code.json"),
        ("acp:cline", "CLINE_DIR", "data/settings/providers.json"),
        ("acp:cline", "CLINE_DATA_DIR", "settings/providers.json"),
        ("acp:cline", "CLINE_PROVIDER_SETTINGS_PATH", ""),
        ("acp:kilo", "XDG_DATA_HOME", "kilo/auth.json"),
        ("acp:qwen-code", "QWEN_HOME", "subscription_credentials.json"),
    ],
)
def test_a_moved_folder(
    provider_id: str, name: str, path: str, tmp_path: Path, service: _Service, env: dict[str, str]
) -> None:
    """The reader looks where the provider's own process looks."""
    moved = tmp_path / "moved"
    file = moved / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(_sign_in(provider_id)))
    env[name] = str(moved)
    service.answers = _answers()
    quota = _read(provider_id)
    assert quota["status"] == "ok"
    assert quota["windows"]


# --- Kimi Code ---


def test_kimi_shows_its_windows_and_its_extra_credit(home: Path, service: _Service) -> None:
    """The ratios become percents, and the wallet becomes dollars."""
    _save(home, "acp:kimi-code")
    service.answers = _answers()
    quota = _read("acp:kimi-code")
    assert quota["windows"] == [_window("5h", 25, RESET), _window("7d", 50), _window("month", 75)]
    assert quota["models"] == [{"name": "Code monthly", "used_percent": 10, "resets_at": None}]
    assert quota["balance"] == _usd(12.34)


@pytest.mark.parametrize(
    ("wallet", "balance"),
    [
        (None, None),
        ({"balance": {"type": "OTHER", "amount": 5, "amountLeft": 5}}, None),
        ({"balance": {"type": "BOOSTER", "amount": 0, "amountLeft": 5}}, None),
        ({"balance": {"type": "BOOSTER", "amount": 5}}, 0),
        ({"balance": {"type": "BOOSTER", "amount": 5, "amountLeft": 5}}, 0.01),
        ({"balance": {"type": "BOOSTER", "amount": 5, "amountLeft": 2_500_000}}, 0.03),
        (
            {
                "balance": {"type": "BOOSTER", "amount": 5, "amountLeft": 5_000_000},
                "monthlyChargeLimit": {"priceInCents": "100", "currency": "CNY"},
            },
            None,
        ),
        (
            {
                "balance": {"type": "BOOSTER", "amount": 5, "amountLeft": 5_000_000},
                "monthlyChargeLimit": {"currency": "CNY"},
            },
            0.05,
        ),
    ],
)
def test_the_wallet_of_kimi(wallet: Any, balance: float | None, home: Path, service: _Service) -> None:
    """The wallet follows the CLI's own rules, and only dollars show."""
    _save(home, "acp:kimi-code")
    service.answers = {
        "/coding/v1/usages": {"usages": {"limit_5h": {"used_ratio": 0}, "limit_7d": {}}, "boosterWallet": wallet}
    }
    quota = _read("acp:kimi-code")
    assert quota["windows"] == [_window("5h", 0)]
    assert quota.get("balance") == (None if balance is None else _usd(balance))


def test_kimi_with_no_limit(home: Path, service: _Service) -> None:
    """An answer with no usable ratio gives no number."""
    _save(home, "acp:kimi-code")
    service.answers = {"/coding/v1/usages": {"usages": {"limit_5h": {"used_ratio": "NaN"}}}}
    assert _status("acp:kimi-code") == "none"


def test_a_kimi_sign_in_for_another_server(home: Path, service: _Service) -> None:
    """The CLI keeps such a sign-in in a file with another name; the CLI is not signed out."""
    path = home / ".kimi-code" / "credentials" / "kimi-code-env-abc.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_sign_in("acp:kimi-code")))
    assert _status("acp:kimi-code") == "unavailable"
    assert service.sent == []


# --- Cline ---


def _cline(settings_: dict[str, Any]) -> dict[str, Any]:
    """Return a Cline provider file with these settings."""
    return {"providers": {"cline": {"settings": settings_}}}


def _jwt(ends_in: float) -> str:
    """Return an unsigned JWT that ends in some seconds."""
    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time() + ends_in)}).encode()).decode().rstrip("=")
    return f"head.{claims}.sign"


def test_cline_shows_its_balance_and_its_pass(home: Path, service: _Service) -> None:
    """The balance counts in millionths of a dollar, and an unknown window is left out."""
    _save(home, "acp:cline")
    service.answers = _answers()
    quota = _read("acp:cline")
    assert quota["balance"] == _usd(12.34)
    assert quota["windows"] == [_window("5h", 10, RESET), _window("7d", 20), _window("month", 30)]


@pytest.mark.parametrize(
    "limits",
    [
        _Response("{}", 404),
        _Response("no json"),
        {"success": False, "error": "no plan"},
        {"success": True, "data": {"limits": None}},
        {"success": True, "data": {"limits": [None, {"type": ["weekly"]}, {"type": "weekly", "percentUsed": None}]}},
    ],
)
def test_cline_without_a_pass_keeps_its_balance(limits: Any, home: Path, service: _Service) -> None:
    """A failed ClinePass read hides nothing and invents nothing."""
    _save(home, "acp:cline")
    service.answers = {**_answers(), "/api/v1/users/me/plan/usage-limits": limits}
    quota = _read("acp:cline")
    assert (quota["status"], quota["windows"], quota["balance"]) == ("ok", [], _usd(12.34))


def test_cline_shows_the_balance_of_the_active_organization(home: Path, service: _Service) -> None:
    """The CLI pays from the active organization."""
    _save(home, "acp:cline")
    organizations = [{"organizationId": "org-1", "active": False}, {"organizationId": "org-2", "active": True}]
    service.answers = {
        **_answers(),
        "/api/v1/users/me": {"success": True, "data": {"id": "user/1", "organizations": organizations}},
        "/api/v1/organizations/org-2/balance": {"success": True, "data": {"balance": 1_000_000}},
    }
    assert _read("acp:cline")["balance"] == _usd(1)


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        ("/api/v1/users/user%2F1/balance", {"success": False, "data": {"balance": 5}}),
        ("/api/v1/users/user%2F1/balance", {"success": True, "data": {}}),
        ("/api/v1/users/me", {"success": True, "data": {}}),
    ],
)
def test_a_cline_answer_without_a_balance(path: str, answer: Any, home: Path, service: _Service) -> None:
    """A missing balance is a failure, not a zero."""
    _save(home, "acp:cline")
    service.answers = {**_answers(), path: answer}
    assert _status("acp:cline") == "unavailable"


@pytest.mark.parametrize(
    ("saved", "token"),
    [
        ({"auth": {"accessToken": f"WorkOS:{TOKEN}", "expiresAt": 9e15}, "apiKey": "key"}, f"WorkOS:{TOKEN}"),
        ({"apiKey": "key", "auth": {"apiKey": "other"}}, "key"),
        ({"auth": {"apiKey": "other"}}, "other"),
        ({"baseUrl": "https://api.cline.bot/api/v1/"}, "from-the-user"),
    ],
)
def test_the_token_order_of_cline(
    saved: dict[str, Any], token: str, home: Path, service: _Service, env: dict[str, str]
) -> None:
    """The sign-in comes first, then the saved keys, then the user's variable; a key gets no prefix."""
    env["CLINE_API_KEY"] = "from-the-user"
    _save(home, "acp:cline", _cline(saved))
    service.answers = _answers()
    assert _read("acp:cline")["status"] == "ok"
    assert service.tokens == {token}


def test_a_cline_token_with_its_end_inside(home: Path, service: _Service) -> None:
    """Without a stored end the token itself tells it; an unknown end counts as too old."""
    service.answers = _answers()
    for token, status in ((_jwt(3600), "ok"), (_jwt(60), "unavailable"), (TOKEN, "unavailable")):
        _save(home, "acp:cline", _cline({"auth": {"accessToken": token}, "apiKey": "key"}))
        assert _status("acp:cline") == status
    assert len(service.tokens) == 1


def test_a_cline_server_in_the_file_gets_no_token(home: Path, service: _Service) -> None:
    """A custom server next to the token is not followed."""
    _save(home, "acp:cline", _cline({"apiKey": "key", "baseUrl": "https://proxy.example.com"}))
    assert _status("acp:cline") == "unavailable"
    assert service.sent == []


# --- Kilo ---


def test_kilo_shows_its_pass_next_to_its_balance(home: Path, service: _Service) -> None:
    """The bonus credits are a part of the month."""
    _save(home, "acp:kilo")
    service.answers = _answers()
    quota = _read("acp:kilo")
    assert (quota["windows"], quota["balance"]) == ([_window("month", 25, RESET)], _usd(12.5))
    assert parse_qs(urlsplit(str(service.sent[0].url)).query) == {"batch": ["1"], "input": ['{"0":null}']}


@pytest.mark.parametrize(
    "answer",
    [
        [{"result": {"data": {"subscription": None}}}],
        [{"result": {"data": {"json": {"subscription": None}}}}],
        _kilo_pass(status="canceled"),
        _kilo_pass(currentPeriodBaseCreditsUsd=None, currentPeriodUsageUsd=None),
        _kilo_pass(currentPeriodBaseCreditsUsd=0, currentPeriodBonusCreditsUsd=0),
    ],
)
def test_kilo_without_a_live_pass(answer: Any, home: Path, service: _Service) -> None:
    """Without a pass only the balance shows, with no note."""
    _save(home, "acp:kilo")
    service.answers = {"/api/trpc/kiloPass.getState": answer}
    quota = _read("acp:kilo")
    assert (quota["status"], quota["windows"], quota["balance"]) == ("ok", [], _usd(12.5))
    assert "partial" not in quota


@pytest.mark.parametrize("answer", [[], [{"error": {"code": -32001}}], [{"result": {"data": {}}}]])
def test_a_kilo_answer_in_another_format(answer: Any, home: Path, service: _Service) -> None:
    """An unknown format is a failure, not an account without a pass."""
    _save(home, "acp:kilo")
    service.answers = {"/api/trpc/kiloPass.getState": answer}
    assert _status("acp:kilo") == "unavailable"


def test_the_token_order_of_kilo(home: Path, service: _Service, env: dict[str, str]) -> None:
    """The user's variable with a sign-in comes first, then the file, then the user's key."""
    service.answers = _answers()
    env["KILO_API_KEY"] = "from-the-user"
    expected = ["from-the-user"]
    assert _read("acp:kilo")["windows"]
    _save(home, "acp:kilo", {"kilo": {"type": "api", "key": "from-the-file"}})
    env["KILO_AUTH_CONTENT"] = "no json"
    expected.append("from-the-file")
    assert _read("acp:kilo")["windows"]
    env["KILO_AUTH_CONTENT"] = json.dumps(_sign_in("acp:kilo"))
    expected.append(TOKEN)
    assert _read("acp:kilo")["windows"]
    assert [_headers(request)["Authorization"] for request in service.sent] == [f"Bearer {token}" for token in expected]


@pytest.mark.parametrize("server", ["https://kilo.example.com", "http://localhost:3000", "https://api.kilo.ai/path"])
def test_a_kilo_token_with_a_server_is_not_sent(server: str, home: Path, service: _Service) -> None:
    """The CLI sends such a token to the server that it names, so Skynet sends it nowhere."""
    _save(home, "acp:kilo", _sign_in("acp:kilo", token=f"{server}:{TOKEN}"))
    assert _status("acp:kilo") == "unavailable"
    assert service.sent == []


def test_a_kilo_that_is_signed_out_reads_no_file(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the CLI itself fails, its status shows and the sign-in stays closed."""

    def _signed_out(_id: str) -> dict[str, Any]:
        """Fail as a signed-out CLI does."""
        raise plan_usage.SignedOutError

    monkeypatch.setattr(plan_usage, "_kilo", _signed_out)
    monkeypatch.setattr(plan_usage_oauth, "_kilo_pass", lambda _id: pytest.fail("the sign-in was read"))
    _save(home, "acp:kilo")
    assert _read("acp:kilo")["status"] == "reconnect"


# --- Qwen Code ---


def test_qwen_shows_what_is_used(home: Path, service: _Service) -> None:
    """The service gives what is left of the week."""
    _save(home, "acp:qwen-code")
    service.answers = _answers()
    assert _read("acp:qwen-code")["windows"] == [_window("7d", 70, RESET)]


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ({"status": "PENDING"}, "none"),
        ({"remainingPercent": None}, "none"),
        ({"remainingPercent": 101}, "unavailable"),
        ({"remainingPercent": -1}, "unavailable"),
        ({"remainingPercent": True}, "unavailable"),
        ({"remainingPercent": "30"}, "unavailable"),
    ],
)
def test_a_qwen_answer_without_a_number(answer: Any, status: str, home: Path, service: _Service) -> None:
    """A missing number is never a guess, and a wrong one is a failure."""
    _save(home, "acp:qwen-code")
    service.answers = {"/api/v1/usage": answer}
    assert _status("acp:qwen-code") == status


@pytest.mark.parametrize("change", [{"baseUrl": "https://auth.example.com"}, {"clientId": "other"}])
def test_a_qwen_sign_in_for_another_server(change: dict[str, str], home: Path, service: _Service) -> None:
    """A sign-in that another service gave is not sent."""
    _save(home, "acp:qwen-code", {**_sign_in("acp:qwen-code"), **change})
    assert _status("acp:qwen-code") == "unavailable"
    assert service.sent == []
