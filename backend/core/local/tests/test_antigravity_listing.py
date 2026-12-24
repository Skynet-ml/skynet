"""Tests: only a user action starts ``agy acp``, and a tagged Codex model lists only Codex.

A signed-out ``agy acp`` opens a browser sign-in, so each test counts the starts of a fake ``agy``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from core.api import local_model_menu
from core.api.routers import generalist_agent
from core.api.routers.local_runtime import create_local_runtime_router
from core.api.tests.conftest import bypass_auth
from core.config import settings
from core.local import cli_accounts
from core.local.chat_providers import antigravity, codex, registry
from core.local.chat_providers.base import ProviderModel
from core.models import ModelConfig

_AGY = """#!{python}
import json, pathlib, sys
here = pathlib.Path({folder!r})
with (here / "starts").open("a") as log:
    log.write("x")
state = (here / "state").read_text()
if state == "broken":
    sys.exit(1)
options = [{{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": "pro",
             "options": [{{"value": "pro", "name": "Pro"}}]}}]
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    answer = {{"jsonrpc": "2.0", "id": message["id"]}}
    if message["method"] == "authenticate" and state == "signed_out":
        answer["error"] = {{"code": -32000, "message": "Authentication required"}}
    elif message["method"] == "initialize":
        answer["result"] = {{"protocolVersion": 1, "agentCapabilities": {{}}, "authMethods": []}}
    elif message["method"] == "session/new":
        answer["result"] = {{"sessionId": "s", "configOptions": options}}
    else:
        answer["result"] = {{}}
    print(json.dumps(answer), flush=True)
"""


class _Clis:
    """The fake Antigravity and Codex of one test."""

    def __init__(self, folder: Path) -> None:
        """Start signed out.

        Args:
            folder: Holds the fake ``agy`` and its state.
        """
        self.folder = folder
        self.codex: list[str | None] = []
        self.codex_answers = True
        self.sign("signed_out")

    def sign(self, state: str) -> None:
        """Set how ``agy`` answers.

        Args:
            state: ``signed_in``, ``signed_out`` or ``broken``.
        """
        (self.folder / "state").write_text(state)

    @property
    def starts(self) -> int:
        """Return how many times ``agy`` started."""
        log = self.folder / "starts"
        return len(log.read_text()) if log.exists() else 0

    async def list_codex(self, account: str | None = None) -> list[ProviderModel]:
        """List one Codex model named after the account.

        Args:
            account: The account, or ``None`` for the default.

        Returns:
            The model, or nothing when the CLI fails.
        """
        self.codex.append(account)
        return [ProviderModel(account or "main", "Model")] if self.codex_answers else []


@pytest.fixture
def clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Clis:
    """Give the Mac app a fake ``agy`` and a fake Codex, with nothing listed yet.

    Args:
        tmp_path: Holds the state.
        monkeypatch: Replaces the providers, the caches and the other model sources.

    Returns:
        The fakes.
    """
    fakes = _Clis(tmp_path)
    binary = tmp_path / "agy"
    binary.write_text(_AGY.format(python=sys.executable, folder=str(tmp_path)))
    binary.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state-dir"))

    async def no_agents() -> list[Any]:
        """List no registry agent."""
        return []

    monkeypatch.setattr(registry.acp_registry, "refresh_providers", no_agents)
    monkeypatch.setattr(registry, "PROVIDERS", {"codex-cli": codex.PROVIDER, "antigravity": antigravity.PROVIDER})
    monkeypatch.setattr(codex.PROVIDER, "available", lambda: True)
    monkeypatch.setattr(codex.PROVIDER, "list_models", fakes.list_codex)
    monkeypatch.setattr(codex.PROVIDER, "list_account_models", fakes.list_codex)
    for name, empty in (("_antigravity_models", []), ("_antigravity_listing", None), ("_codex_rows", {})):
        monkeypatch.setattr(registry, name, empty, raising=False)
    monkeypatch.setattr(local_model_menu, "_last_cli_rows", None)
    monkeypatch.setattr(local_model_menu, "_cli_warmup", None)
    monkeypatch.setattr(local_model_menu, "key_and_managed_models", lambda _engine, _user: [])
    return fakes


async def _menu(query: str = "") -> tuple[list[str], list[str]]:
    """Read the composer's model list.

    Args:
        query: The request's query.

    Returns:
        The model ids, then the signed-out CLIs.
    """
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get(f"/local/host-cli/models{query}")).json()
    return [row["value"] for row in body["models"]], [row["provider"] for row in body["signed_out"]]


async def _turn(*tagged: str, account: str | None = None) -> set[str]:
    """Build the subagent models of a turn's start.

    Args:
        *tagged: The tagged models.
        account: The Codex account that the user picked.

    Returns:
        The models that a subagent can run on.
    """
    catalog = await generalist_agent._turn_subagent_catalog(
        ModelConfig(name="codex-cli/main"), cast(Any, object()), "u", True, tagged=tagged, codex_pick=account
    )
    assert catalog is not None
    return set(catalog.efforts)


async def _subagent_call() -> set[str]:
    """Read the models again, as each subagent call does.

    Returns:
        The models that a subagent can run on.
    """
    catalog = await generalist_agent._subagent_catalog(ModelConfig(name="codex-cli/main"), cast(Any, object()), "u")
    return set(catalog.efforts)


async def _warmed() -> None:
    """Wait for the background listing of the first turn."""
    assert local_model_menu._cli_warmup is not None
    await local_model_menu._cli_warmup


@pytest.mark.parametrize("trigger", ["menu", "account_menu", "first_turn", "subagent_call", "tag"])
async def test_no_listing_without_a_pick_starts_antigravity(clis: _Clis, trigger: str) -> None:
    """The composer's mount, a switch to Local, a provider change, a turn and a subagent call start no ``agy``.

    Args:
        clis: The fake CLIs.
        trigger: What lists the models.
    """
    if trigger == "menu":
        assert await _menu() == (["codex-cli/main", "antigravity/default"], [])
    elif trigger == "account_menu":
        assert (await _menu("?codex_account=work&claude_account=home"))[0][-1] == "antigravity/default"
    elif trigger == "first_turn":
        await _turn()
        await _warmed()
        assert await _turn() == {"codex-cli/main"}
    elif trigger == "subagent_call":
        assert await _subagent_call() == {"codex-cli/main"}
    else:
        await _turn("antigravity/pro")
        await _warmed()
        assert "antigravity/pro" not in await _turn("antigravity/pro")
    assert clis.starts == 0


async def test_a_pick_lists_antigravity_once_and_each_later_list_uses_the_answer(clis: _Clis) -> None:
    """The user's pick starts ``agy`` alone, and the menu, the turns and the subagents then know its models.

    Args:
        clis: The fake CLIs.
    """
    clis.sign("signed_in")
    await _turn()
    await _warmed()
    clis.codex.clear()
    models = ["antigravity/default", "antigravity/pro"]
    assert await _menu("?provider=antigravity") == (models, [])
    assert (clis.starts, clis.codex) == (1, [])
    assert (await _menu())[0] == ["codex-cli/main", *models]
    # The turn's cached list is older than the pick, and the tag still finds the model.
    assert "antigravity/pro" in await _turn("antigravity/pro")
    assert set(models) <= await _subagent_call()
    assert clis.starts == 1


async def test_a_signed_out_or_failed_antigravity_starts_again_only_for_a_pick(clis: _Clis) -> None:
    """A signed-out answer stays known, two picks open one sign-in, and a failure keeps the models.

    Args:
        clis: The fake CLIs.
    """
    pick = "?provider=antigravity"
    signed_out = (["antigravity/default"], ["antigravity"])
    assert await asyncio.gather(_menu(pick), _menu(pick)) == [signed_out, signed_out]
    assert clis.starts == 1
    assert (await _menu())[1] == ["antigravity"]
    assert await _subagent_call() == {"codex-cli/main"}
    assert clis.starts == 1
    clis.sign("signed_in")
    listed = (["antigravity/default", "antigravity/pro"], [])
    assert await _menu(pick) == listed
    clis.sign("broken")
    assert await _menu(pick) == listed
    assert clis.starts == 3


async def test_a_tagged_codex_model_lists_only_codex_once_for_each_account(clis: _Clis) -> None:
    """A tag that the default list misses asks Codex for the chat's account, not once more for each message.

    Args:
        clis: The fake CLIs.
    """
    work = cli_accounts.add("codex-cli", "Work").id
    await _turn()
    await _warmed()
    clis.codex.clear()
    for _ in range(3):
        assert f"codex-cli/{work}" in await _turn(f"codex-cli/{work}", account=work)
        assert "codex-cli/gone" not in await _turn("codex-cli/gone", account=work)
        # The warm-up gave the default account's rows.
        assert "codex-cli/gone" not in await _turn("codex-cli/gone")
    assert clis.codex == [work]
    assert clis.starts == 0


async def test_a_failed_codex_list_keeps_the_models_and_does_not_repeat(clis: _Clis) -> None:
    """A Codex that gives no models is not asked again by the next message, and loses no known model.

    Args:
        clis: The fake CLIs.
    """
    clis.codex_answers = False
    for _ in range(2):
        await _turn("codex-cli/main-2")
    await _warmed()
    clis.codex.clear()
    await _turn("codex-cli/main-2")
    assert clis.codex == []
    clis.codex_answers = True
    await _menu("?provider=codex-cli")
    clis.codex_answers = False
    await _menu("?provider=codex-cli")
    assert [row["value"] for row in await registry.tagged_rows("codex-cli")] == ["codex-cli/main"]
