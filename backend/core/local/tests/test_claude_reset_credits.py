"""Test the Claude limit resets with a fake sign-in, a temp folder and a stubbed network."""

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from core.local import claude_reset_credits
from core.local.claude_reset_credits import ClaudeResetError, ResetRequests

NOW = datetime(2026, 7, 1, tzinfo=UTC)
TOKEN = "fake-token"
REQUEST_ID = "11111111-2222-3333-4444-555555555555"
Service = Callable[..., list[tuple[str, str, dict[str, Any]]]]


def _grant(grant_id: str, **fields: Any) -> dict[str, Any]:
    """Write a grant that the user can use.

    Args:
        grant_id: Its id.
        **fields: The fields to change.

    Returns:
        The grant.
    """
    return {"id": grant_id, "resets_left": 1, "usable_now": True, "ends_at": "2026-07-10T00:00:00Z", **fields}


def _block(*grants: Any, next_id: str | None = "a", **fields: Any) -> dict[str, Any]:
    """Write the part of the usage answer that has the resets.

    Args:
        *grants: The grants.
        next_id: The grant that Claude uses next.
        **fields: The fields to change.

    Returns:
        The block.
    """
    return {"eligible": True, "grants": list(grants), "next_grant_id": next_id, **fields}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Sign a fake account in to a temp folder, on a computer that is not a Mac.

    Args:
        tmp_path: The folder.
        monkeypatch: The patcher.

    Returns:
        The environment of the account.
    """
    monkeypatch.setattr(claude_reset_credits, "_ON_MAC", False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _sign_in(tmp_path / "claude", tmp_path / "claude", TOKEN, "org/1")
    return {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")}


def _sign_in(folder: Path, account_folder: Path, token: str, organization: str) -> None:
    """Write the files of a signed-in Claude Code.

    Args:
        folder: Gets the sign-in.
        account_folder: Gets the file that names the account.
        token: The token.
        organization: The organization.
    """
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": f" {token} "}}))
    (account_folder / ".claude.json").write_text(json.dumps({"oauthAccount": {"organizationUuid": organization}}))


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Service:
    """Stub the network.

    Args:
        monkeypatch: The patcher.

    Returns:
        A function that sets the answer and gives the log of ``(method, url, details)``.
    """

    def answer(status: int = 200, body: Any = None, error: Exception | None = None) -> list[Any]:
        """Set the next answers."""
        log: list[Any] = []

        def send(method: str, url: str, **details: Any) -> requests.Response:
            """Log one request with its signed headers, and answer it."""
            auth = details.pop("auth")
            signed = auth(requests.Request(method, url, headers=details.pop("headers")).prepare())
            log.append((method, url, {**details, "headers": dict(signed.headers)}))
            if error is not None:
                raise error
            response = requests.Response()
            response.status_code = status
            response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
            return response

        monkeypatch.setattr(claude_reset_credits.requests, "request", send)
        return log

    return answer


def _claim(env: dict[str, str]) -> str:
    """Use the reset ``a``, or give the reason of the failure.

    Args:
        env: The environment of the account.

    Returns:
        The outcome or the reason.
    """
    try:
        return claude_reset_credits.claim_reset(env, "2.1.0", "a", REQUEST_ID)
    except ClaudeResetError as error:
        return error.reason


def test_resets_are_grouped_by_what_they_refill() -> None:
    """Each kind is one option, in a fixed order, and names its first grant."""
    parsed = claude_reset_credits.parse_credits(
        _block(
            _grant("weekly_a", clears=["seven_day"]),
            _grant("fable_a", gives_back_weekly=True, ends_at=None),
            _grant("fable_b", gives_back_weekly=True, type="weekly"),
            _grant("session_a", type="session"),
            _grant("spent", resets_left=0, type="full"),
            next_id="weekly_a",
        ),
        NOW,
    )
    assert parsed is not None
    assert [(item["id"], item["kind"], item["count"]) for item in parsed["options"]] == [
        ("session_a", "session", 1),
        ("weekly_a", "weekly", 1),
        ("fable_a", "fable", 2),
    ]
    assert [item["expires_at"] for item in parsed["options"]] == [
        "2026-07-10T00:00:00+00:00",
        "2026-07-10T00:00:00+00:00",
        None,
    ]
    assert (parsed["resets_available"], parsed["next_id"]) == (4, "weekly_a")
    assert parsed["resets_expire_at"] == "2026-07-10T00:00:00+00:00"


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        ({"clears": ["five_hour"]}, "session"),
        ({"clears": ["seven_day", "seven_day_opus"]}, "weekly"),
        ({"clears": ["five_hour", "seven_day"]}, "full"),
        ({}, "full"),
        ({"type": "new", "clears": ["five_hour"]}, "session"),
    ],
)
def test_a_reset_without_a_known_type_is_named_by_what_it_clears(fields: dict[str, Any], kind: str) -> None:
    """The cleared limits decide the kind."""
    parsed = claude_reset_credits.parse_credits(_block(_grant("a", **fields)), NOW)
    assert parsed is not None
    assert [item["kind"] for item in parsed["options"]] == [kind]


@pytest.mark.parametrize(
    "bad",
    [
        "text",
        _grant("UPPER"),
        _grant("x" * 41),
        _grant("b", resets_left=-1),
        _grant("b", resets_left=True),
        _grant("b", resets_left="1"),
        _grant("b", paused="no"),
        _grant("b", clears="five_hour"),
        _grant("b", ends_at=5),
        _grant("b", paused=True),
        _grant("b", usable_now=False),
        _grant("b", ends_at="2026-06-30T23:59:59Z"),
        _grant("b", ends_at="2026-07-10"),
        _grant("b", ends_at="2026-09-31T00:00:00Z"),
    ],
)
def test_a_grant_that_is_malformed_expired_or_not_usable_is_left_out(bad: Any) -> None:
    """The bad grant goes away and the good one stays."""
    parsed = claude_reset_credits.parse_credits(_block(bad, _grant("a")), NOW)
    assert parsed is not None
    assert (parsed["resets_available"], [item["id"] for item in parsed["options"]]) == (1, ["a"])


@pytest.mark.parametrize("next_id", [None, "gone"])
def test_no_next_grant_means_no_resets(next_id: str | None) -> None:
    """Claude names the grant that it uses next; without it nothing can be used."""
    parsed = claude_reset_credits.parse_credits(_block(_grant("a"), next_id=next_id), NOW)
    assert parsed == {"resets_available": 0, "resets_expire_at": None, "next_id": None, "options": []}


@pytest.mark.parametrize("block", [None, [], {}, _block(_grant("a"), eligible=False), _block(grants="x")])
def test_an_account_that_is_not_eligible_has_no_document(block: Any) -> None:
    """A block of another shape is the same as none."""
    assert claude_reset_credits.parse_credits(block, NOW) is None


def test_the_read_sends_the_token_only_in_the_header(env: dict[str, str], service: Service) -> None:
    """The request goes to Claude's service, follows no redirect and has Claude Code's headers."""
    log = service(200, {"cedar_ember": _block(_grant("a", ends_at=None))})
    credits = claude_reset_credits.read_credits(env, lambda: "2.1.0")
    [(method, url, details)] = log
    assert (method, url) == ("GET", "https://api.anthropic.com/api/oauth/usage?cedar_ember=1&skip_spend=1")
    assert details["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert details["headers"]["anthropic-beta"] == "oauth-2025-04-20"
    assert details["headers"]["User-Agent"] == "claude-cli/2.1.0 (external, cli)"
    assert (details["allow_redirects"], details["timeout"]) == (False, 10.0)
    assert credits is not None
    assert credits["next_id"] == "a"
    assert TOKEN not in json.dumps(credits)


@pytest.mark.parametrize(
    "answer",
    [(401, {}), (429, {}), (500, {}), (302, {}), (200, b"<html>"), (200, []), (200, None, requests.Timeout("slow"))],
)
def test_a_failed_read_gives_nothing(
    env: dict[str, str], service: Service, answer: tuple[Any, ...], caplog: pytest.LogCaptureFixture
) -> None:
    """No failure raises, because the limits must still show, and none puts the token in a log."""
    caplog.set_level(logging.DEBUG)
    service(*answer)
    assert claude_reset_credits.read_credits(env, lambda: "2.1.0") is None
    assert TOKEN not in caplog.text


def test_without_a_readable_sign_in_nothing_is_sent(
    env: dict[str, str], service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Mac, no version, a damaged file and a signed-out folder all send no request."""
    log = service(200, {})
    assert claude_reset_credits.read_credits(env, lambda: None) is None
    monkeypatch.setattr(claude_reset_credits, "_ON_MAC", True)
    assert claude_reset_credits.read_credits(env, lambda: pytest.fail("asked the version")) is None
    assert _claim(env) == "signedOut"
    monkeypatch.setattr(claude_reset_credits, "_ON_MAC", False)
    file = tmp_path / "claude" / ".credentials.json"
    for text in ("{", '{"claudeAiOauth": {"accessToken": 5}}', "[]"):
        file.write_text(text)
        assert claude_reset_credits.read_credits(env, lambda: "2.1.0") is None
        assert _claim(env) == "loginUnreadable"
    file.unlink()
    assert claude_reset_credits.read_credits(env, lambda: "2.1.0") is None
    assert _claim(env) == "signedOut"
    assert log == []


def test_the_claim_names_the_organization_the_grant_and_the_request(env: dict[str, str], service: Service) -> None:
    """The organization is escaped, and the request has a longer time limit."""
    log = service(200, {"result": "reset"})
    assert _claim(env) == "reset"
    [(method, url, details)] = log
    assert (method, url) == ("POST", "https://api.anthropic.com/api/organizations/org%2F1/reset_rate_limits")
    assert details["json"] == {"program": "cedar_ember", "grant_id": "a", "request_id": REQUEST_ID}
    assert (details["allow_redirects"], details["timeout"]) == (False, 25.0)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ((200, {"result": "not_limited"}), "nothingToReset"),
        ((200, {"result": "already_used"}), "alreadyRedeemed"),
        ((200, {"result": "ineligible"}), "noCredit"),
        ((200, {"result": "cooldown"}), "coolingDown"),
        ((200, {"result": "unavailable"}), "unconfirmed"),
        ((200, {"result": "surprise"}), "requestFailed"),
        ((200, {"result": ["reset"]}), "requestFailed"),
        ((200, b"<html>"), "requestFailed"),
        ((302, {"result": "reset"}), "requestFailed"),
        ((500, {}), "requestFailed"),
        ((429, {}), "rateLimited"),
        ((401, {}), "signedOut"),
        ((403, {}), "signedOut"),
        ((200, None, requests.ConnectionError("down")), "requestFailed"),
    ],
)
def test_each_answer_has_one_meaning(
    env: dict[str, str], service: Service, answer: tuple[Any, ...], expected: str
) -> None:
    """Only a clear answer of Claude is an outcome."""
    service(*answer)
    assert _claim(env) == expected


def test_a_failed_claim_does_not_show_the_token(env: dict[str, str], service: Service) -> None:
    """The error that the route can log has only the reason."""
    service(200, None, requests.ConnectionError(f"Bearer {TOKEN}"))
    with pytest.raises(ClaudeResetError) as caught:
        claude_reset_credits.claim_reset(env, "2.1.0", "a", REQUEST_ID)
    assert TOKEN not in "".join(traceback.format_exception(caught.value))


def test_an_unclear_account_or_a_bad_id_sends_nothing(env: dict[str, str], service: Service, tmp_path: Path) -> None:
    """The claim needs the organization and a valid grant id."""
    log = service(200, {"result": "reset"})
    with pytest.raises(ClaudeResetError, match="malformedCredit"):
        claude_reset_credits.claim_reset(env, "2.1.0", "../x", REQUEST_ID)
    file = tmp_path / "claude" / ".claude.json"
    file.write_text("{")
    assert _claim(env) == "accountUnreadable"
    file.write_text("{}")
    assert _claim(env) == "signedOut"
    assert log == []


def test_each_account_uses_its_own_folder(env: dict[str, str], service: Service, tmp_path: Path) -> None:
    """Without a folder variable, the sign-in is in ``~/.claude`` and the account file in the home folder."""
    home = tmp_path / "home"
    _sign_in(home / ".claude", home, "home-token", "home-org")
    log = service(200, {"result": "reset"})
    assert [_claim({}), _claim(env)] == ["reset", "reset"]
    assert [(url.split("/")[5], details["headers"]["Authorization"]) for _, url, details in log] == [
        ("home-org", "Bearer home-token"),
        ("org%2F1", f"Bearer {TOKEN}"),
    ]


@pytest.mark.parametrize(
    ("reason", "same"),
    [("requestFailed", True), ("unconfirmed", True), ("rateLimited", False), ("coolingDown", False)],
)
def test_only_an_unanswered_claim_keeps_its_request_id(reason: str, same: bool) -> None:
    """A second try of a claim that Claude can have done must not use a second reset."""
    ids: list[str] = []

    def claim(request_id: str) -> str:
        """Fail the first time only."""
        ids.append(request_id)
        if len(ids) == 1:
            raise ClaudeResetError(reason)
        return "reset"

    resets = ResetRequests()
    with pytest.raises(ClaudeResetError):
        resets.redeem("a", claim, lambda _answer: True)
    resets.redeem("b", claim, lambda _answer: True)
    resets.redeem("a", claim, lambda _answer: True)
    resets.redeem("a", claim, lambda _answer: True)
    assert (ids[0] == ids[2]) is same
    assert len(set(ids)) == (3 if same else 4)
