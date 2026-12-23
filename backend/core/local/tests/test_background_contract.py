"""One contract for background work after the reply, over every chat provider."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import httpx
import pytest
from fastapi import FastAPI

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import local_cli_usage as local_cli_usage_router
from core.config import settings
from core.local.chat_providers import kept_clis, registry
from core.local.chat_providers.base import BackgroundEnded
from core.local.cli_catalog import CLI_PROVIDER_IDS, CliProvider
from core.local.tests import test_chat_provider_claude as claude_fakes
from core.local.tests import test_chat_provider_codex as codex_fakes

fake_cli = claude_fakes.fake_cli
fake_codex = codex_fakes.fake_codex

# The CLIs that stay up for their open work.
KEPT = ("claude-code", "codex-cli")


@pytest.fixture
async def ends() -> AsyncIterator[list[BackgroundEnded]]:
    """Collect the ends that come after a turn, and leave no kept CLI.

    Yields:
        The ends, in order.
    """
    yield []
    kept_clis.kill_all()
    kept_clis.sign_outs.clear()
    await asyncio.gather(*kept_clis.closing, return_exceptions=True)


async def _keep(provider_id: str, request: pytest.FixtureRequest, tmp_path: Path, ends: list[BackgroundEnded]) -> int:
    """Run one turn that leaves work open, so the provider's CLI stays up.

    Args:
        provider_id: The provider.
        request: Gives the provider's fake CLI.
        tmp_path: The test's folder.
        ends: Gets the ends after the turn.

    Returns:
        The kept CLI's process id.
    """
    if provider_id == "codex-cli":
        fake = request.getfixturevalue("fake_codex")
        await codex_fakes._keep(tmp_path, fake, ends, "background_session")
    else:
        request.getfixturevalue("fake_cli")
        session = claude_fakes.claude.PROVIDER.create()
        env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_BG_LONG": "1"}
        config = claude_fakes._kept_config(tmp_path, env=env, on_wake=lambda: None, on_background_end=ends.extend)
        await claude_fakes._collect(session, config)
        await session.close()
    [entry] = kept_clis.kept.values()
    assert entry.provider_id == provider_id
    assert entry.open_tasks
    return entry.proc.pid


def test_every_cli_with_a_sign_out_names_its_provider() -> None:
    """A CLI that the sign-out route takes has a provider, and each kept CLI has a sign-out that ends it."""
    assert set(CLI_PROVIDER_IDS) == set(get_args(CliProvider))
    keeps = {name for name, factory in registry.PROVIDERS.items() if "background_work" in factory.capabilities}
    assert keeps == set(KEPT)
    assert keeps <= set(CLI_PROVIDER_IDS.values()) <= set(registry.PROVIDERS)


@pytest.mark.parametrize("cli", get_args(CliProvider))
@pytest.mark.parametrize("provider_id", KEPT)
async def test_a_sign_out_ends_the_kept_cli_of_that_provider_only(
    provider_id: str,
    cli: CliProvider,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    ends: list[BackgroundEnded],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sign-out route ends the CLI and its commands, and the chat hears why its work is lost.

    Args:
        provider_id: The provider whose CLI is kept.
        cli: The CLI that the user signs out.
        request: Gives the provider's fake CLI.
        tmp_path: The test's folder.
        ends: The ends after the turn.
        monkeypatch: Replaces the vendor's sign-out.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "sign_out_cli", lambda *_a: {"status": "signed_out"})
    pid = await _keep(provider_id, request, tmp_path, ends)
    calls = kept_clis.open_background_calls()
    app = FastAPI()
    app.include_router(local_cli_usage_router.create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/local/cli-usage/{cli}/logout")
    assert response.json() == {"status": "signed_out"}
    if CLI_PROVIDER_IDS[cli] != provider_id:
        assert kept_clis.open_background_calls() == calls
        assert not ends
        return
    assert not kept_clis.kept
    await codex_fakes._until(lambda: bool(ends))
    assert ends == [BackgroundEnded(call, "lost", kept_clis.LOST_SIGNED_OUT) for call in calls]
    pids = [pid]
    if provider_id == "codex-cli":
        pids += [entry["child"] for entry in codex_fakes._log(tmp_path) if "child" in entry]
        assert len(pids) == 2
    for each in pids:
        assert await claude_fakes._gone(each)
