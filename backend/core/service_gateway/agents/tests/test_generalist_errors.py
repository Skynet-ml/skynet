"""Tests for the ``usage_limit`` code on a chat turn that a capped subscription CLI ended (SKY-1190, SKY-1209)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import litellm

from core.billing.host_agent import RATE_LIMITED_CODE, SubscriptionRateLimitedError
from core.local.cli_quota import CLI_BUY_URLS
from core.service_gateway.agents.generalist import USAGE_LIMIT_CODE, _turn_error_payload
from core.service_gateway.agents.pi_bridge import PiBridgeError

MODEL = "anthropic/claude-opus-4.5"
RESET_AT = "2030-01-01T05:00:00+00:00"


def _body(reset_at: str | None = RESET_AT) -> dict[str, object]:
    """Build the host-CLI capability's 429 body for a capped Claude CLI.

    Args:
        reset_at: The ISO reset time, or ``None`` when the CLI named none.

    Returns:
        The body.
    """
    code = RATE_LIMITED_CODE
    return {
        "error": {
            "type": code,
            "code": code,
            "message": "claude hit its limit",
            "provider": "claude",
            "reset_at": reset_at,
        }
    }


def _rate_limit(text: str) -> litellm.RateLimitError:
    """Build litellm's typed 429 with ``text`` as the provider message.

    Args:
        text: The provider text.

    Returns:
        The error.
    """
    return litellm.RateLimitError(text, llm_provider="openai", model=MODEL)


def test_json_body_is_a_usage_limit_not_capacity() -> None:
    """The capability's JSON 429 gets ``usage_limit`` with the CLI, reset time and model."""
    payload = _turn_error_payload(_rate_limit(json.dumps(_body())), MODEL)
    assert payload["code"] == USAGE_LIMIT_CODE
    assert payload["provider"] == "claude"
    assert payload["reset_at"] == RESET_AT
    assert payload["model"] == MODEL
    assert payload["buy_url"] == CLI_BUY_URLS["claude"]
    assert payload["error"]


def test_dict_repr_body_is_a_usage_limit() -> None:
    """A body that the client printed as a Python dict gives the same fields."""
    payload = _turn_error_payload(_rate_limit(f"OpenAIException - {_body()!r}"), MODEL)
    assert payload["code"] == USAGE_LIMIT_CODE
    assert payload["provider"] == "claude"
    assert payload["reset_at"] == RESET_AT


def test_unknown_reset_time_is_left_out() -> None:
    """A cap with no reset time sends no ``reset_at``, in JSON or as a dict repr."""
    for text in (json.dumps(_body(None)), repr(_body(None))):
        payload = _turn_error_payload(_rate_limit(text), MODEL)
        assert payload["code"] == USAGE_LIMIT_CODE
        assert "reset_at" not in payload


def test_cap_under_the_pi_bridge_and_a_group_is_found() -> None:
    """The cap below a Pi bridge error inside a task group still gets ``usage_limit``."""
    try:
        raise PiBridgeError("turn failed") from _rate_limit(json.dumps(_body()))
    except PiBridgeError as bridge:
        group = BaseExceptionGroup("turn", [bridge])
    payload = _turn_error_payload(group, MODEL)
    assert payload["code"] == USAGE_LIMIT_CODE
    assert payload["provider"] == "claude"


def test_typed_cli_cap_is_a_usage_limit() -> None:
    """A ``SubscriptionRateLimitedError`` gives its own CLI and reset time."""
    reset = datetime(2030, 1, 1, 5, tzinfo=UTC)
    payload = _turn_error_payload(SubscriptionRateLimitedError("codex", reset, "codex hit its limit"), None)
    assert payload["code"] == USAGE_LIMIT_CODE
    assert payload["provider"] == "codex"
    assert payload["reset_at"] == reset.isoformat()
    assert "model" not in payload


def test_plain_rate_limit_stays_capacity() -> None:
    """A provider 429 without the capability's code keeps the capacity countdown."""
    payload = _turn_error_payload(_rate_limit('{"error": {"provider": "openai"}}'), MODEL)
    assert payload["code"] == "capacity"
    assert "provider" not in payload


def test_every_cli_has_an_https_buy_url() -> None:
    """Each subscription CLI's card can send the user to buy more use."""
    assert set(CLI_BUY_URLS) == {"claude", "codex", "antigravity"}
    assert all(url.startswith("https://") for url in CLI_BUY_URLS.values())
