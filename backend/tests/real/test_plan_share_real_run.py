"""Opt-in checks of the plan-share meter against the real Codex and Claude subscriptions.

These tests run real CLI calls on the host's signed-in subscriptions and read
their real quotas, so they use plan usage. They run only when
``SKYNET_PLAN_SHARE_REAL=1`` is set. Set ``SKYNET_PLAN_SHARE_CALLS`` to the
number of calls per test (default 3).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.billing.cli_dispatch import CliDispatcher
from core.config import settings
from core.local import plan_share
from core.local.cli_quota import read_cli_quotas

pytestmark = pytest.mark.skipif(
    os.environ.get("SKYNET_PLAN_SHARE_REAL") != "1",
    reason="Set SKYNET_PLAN_SHARE_REAL=1 to run real subscription calls.",
)

_MODELS = {"codex": "openai/gpt-5.6-luna", "claude": "anthropic/claude-haiku-5.5"}
_PROMPT = "Write a 300-word summary of how a hash map handles collisions."


@pytest.mark.parametrize("cli", ["codex", "claude"])
def test_real_calls_meter_the_weekly_share(cli: str, tmp_path: Path) -> None:
    """Real calls add their tokens to the share, and the meter reads the real weekly limit.

    The share is 100%, so the run never stops; the test checks the meter's
    state and logs the estimated draw next to the plan's real rise.

    Args:
        cli: The subscription CLI.
        tmp_path: The plan-share state directory; the CLIs keep their real one.
    """
    real = settings.model_copy(update={"local_mode": True})
    meter_settings = real.model_copy(update={"local_state_dir": str(tmp_path)})
    quotas = read_cli_quotas(real)
    if plan_share.limit_reading(quotas.get(cli) or {}, plan_share.WEEKLY_LIMIT) is None:
        pytest.skip(f"The {cli} weekly limit is unavailable on this host.")
    budget_id = f"real-{cli}"
    plan_share.register_run(
        meter_settings, budget_id, [{"cli": cli, "limit": plan_share.WEEKLY_LIMIT, "percent": 100.0}], quotas
    )
    dispatcher = CliDispatcher(None, cli, _MODELS[cli], "judge", real)
    request = {"model": _MODELS[cli], "messages": [{"role": "user", "content": _PROMPT}]}

    total = 0
    for _ in range(int(os.environ.get("SKYNET_PLAN_SHARE_CALLS", "3"))):
        result = dispatcher.dispatch("/chat/completions", request)
        assert result.status == 200, result.body
        usage = json.loads(result.body)["usage"]
        tokens = usage["prompt_tokens"] + usage["completion_tokens"]
        total += tokens
        stop = plan_share.meter_call(
            meter_settings,
            budget_id,
            cli=cli,
            model=_MODELS[cli],
            tokens=tokens,
            read_quotas=lambda _settings: read_cli_quotas(real),
        )
        assert stop is None

    [state] = plan_share.read_run(meter_settings, budget_id)["shares"]
    assert state["tokens"] == total
    assert state["base_used"] is not None
    assert 0.0 <= plan_share.draw_percent(state) <= 100.0
    plan_share.log_run_end(meter_settings, budget_id)
    print(plan_share.summary_line(budget_id, plan_share.read_run(meter_settings, budget_id)))
