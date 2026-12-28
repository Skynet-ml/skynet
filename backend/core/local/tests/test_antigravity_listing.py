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
from core.exceptions import ServiceError
from core.local import cli_accounts
from core.local.chat_providers import antigravity, antigravity_sign_in, codex, registry
from core.local.chat_providers.base import ChatMode, ProviderModel
from core.models import ModelConfig
from core.service_gateway.agents.cli_turn import CliTurnSettings, run_host_cli_turn
from core.service_gateway.tests.test_cli_turn_accounts import _never, _program

_SIGNED_OUT = ("agent.cli.account_signed_out", {"provider": "antigravity", "account": "first"})
_AGY = """#!{python}
import json, pathlib, sys, time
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
    if message["method"] == "authenticate" and state == "slow":
        while not (here / "signed").exists():
            time.sleep(0.02)
        state = (here / "signed").read_text()
        if state == "broken":
            sys.exit(1)
    if message["method"] == "authenticate" and state == "signed_out":
        answer["error"] = {{"code": -32000, "message": "Authentication required"}}
    elif message["method"] == "initialize":
        answer["result"] = {{"protocolVersion": 1, "agentCapabilities": {{"sessionCapabilities": {{"resume": {{}}}}}}, "authMethods": []}}
    elif message["method"] == "session/new":
        answer["result"] = {{"sessionId": "s", "configOptions": options}}
    elif message["method"] == "session/resume" and state == "session_gone":
        answer["error"] = {{"code": -32602, "message": "No such session"}}
    elif message["method"] == "session/resume" and state == "resume_signed_out":
        answer["error"] = {{"code": -32000, "message": "Authentication required"}}
    elif message["method"] == "session/prompt" and state == "prompt_signed_out":
        answer["error"] = {{"code": -32000, "message": "Authentication required"}}
    elif message["method"] == "session/prompt" and state == "prompt_failed":
        answer["error"] = {{"code": -32603, "message": "Quota exceeded"}}
    elif message["method"] == "session/prompt":
        answer["result"] = {{"stopReason": "end_turn"}}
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
            state: What ``_AGY`` reads: ``slow`` signs in only after :meth:`finish_sign_in`.
        """
        (self.folder / "state").write_text(state)

    def finish_sign_in(self, state: str = "signed_in") -> None:
        """End the wait of a slow sign-in.

        Args:
            state: How it ends: ``signed_in``, ``signed_out`` or ``broken``.
        """
        part = self.folder / "signed.part"
        part.write_text(state)
        part.rename(self.folder / "signed")

    async def started(self, count: int) -> None:
        """Wait until ``agy`` started this many times.

        Args:
            count: The number of starts.
        """
        async with asyncio.timeout(10):
            while self.starts < count:  # noqa: ASYNC110
                await asyncio.sleep(0.02)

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
    monkeypatch.setattr(antigravity_sign_in, "SIGN_IN", antigravity_sign_in.SignIn())
    monkeypatch.setattr(registry, "_account_rows", {})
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
        ModelConfig(name="codex-cli/main"), cast(Any, object()), "u", True, tagged=tagged, picks={"codex-cli": account}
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


async def _pick_failed() -> bool:
    """Pick Antigravity.

    Returns:
        Whether the answer says that its list failed.
    """
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return (await client.get("/local/host-cli/models?provider=antigravity")).json()["failed"]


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


@pytest.mark.parametrize(
    ("state", "failed"), [("signed_in", False), ("signed_out", False), ("broken", True), ("cancel", False)]
)
async def test_a_pick_says_when_antigravity_did_not_list(clis: _Clis, state: str, failed: bool) -> None:
    """Only a failure is an error: not a sign-out, and not a sign-in that the user stopped.

    Args:
        clis: The fake CLIs.
        state: How the listing ends.
        failed: Whether the answer says that it failed.
    """
    # An earlier failure must not stay.
    clis.sign("broken")
    assert await _pick_failed()
    clis.sign("slow" if state == "cancel" else state)
    pick = asyncio.create_task(_pick_failed())
    if state == "cancel":
        await clis.started(2)
        await antigravity_sign_in.SIGN_IN.cancel()
    assert await pick is failed
    assert (await _menu())[1] == (["antigravity"] if state == "signed_out" else [])


async def test_a_tagged_codex_model_lists_only_codex_once_for_each_account(clis: _Clis) -> None:
    """A tag that the default list misses asks Codex for the chat's account, not once more for each message.

    Args:
        clis: The fake CLIs.
    """
    work = cli_accounts.add("codex-cli").id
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
    assert [row["value"] for row in await registry.tagged_rows("codex-cli", {})] == ["codex-cli/main"]


async def _send(folder: Path, *, by_agent: bool = False, events: list[Any] | None = None) -> str:
    """Send one message to a chat on Antigravity.

    Args:
        folder: The chat's folder.
        by_agent: Whether a subagent runs the turn.
        events: Receives the emitted events, or ``None``.

    Returns:
        The reply.
    """
    return await run_host_cli_turn(
        _program(),
        model="antigravity/pro",
        cwd=folder,
        mode=ChatMode.SUPERVISED,
        system_prompt="Be brief.",
        history=[],
        fields={"wizard_state": "{}", "user_message": "hi"},
        state_file=folder / "cli-session.json",
        emit=(events if events is not None else []).append,
        approve=_never,
        turn_settings=CliTurnSettings(subagent=by_agent),
        keep_alive=False,
    )


async def _signed_out_elsewhere(clis: _Clis) -> None:
    """Sign in, then sign out with no sign of it in Skynet.

    Args:
        clis: The fake CLIs.
    """
    clis.sign("signed_in")
    await _menu("?provider=antigravity")
    assert "antigravity/pro" in await _subagent_call()
    clis.sign("signed_out")


async def test_a_slow_sign_in_is_not_cut_and_a_send_waits_for_it(
    clis: _Clis, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing outlives the limit of the other CLIs, and a message sent meanwhile opens no second sign-in.

    Args:
        clis: The fake CLIs.
        tmp_path: The chat's folder.
        monkeypatch: Shortens the limit.
    """
    monkeypatch.setattr(registry, "_LIST_TIMEOUT_SECONDS", 0.1)
    clis.sign("slow")
    pick = asyncio.create_task(_menu("?provider=antigravity"))
    await clis.started(1)
    send = asyncio.create_task(_send(tmp_path))
    await asyncio.sleep(0.5)
    assert (clis.starts, pick.done(), send.done()) == (1, False, False)
    clis.finish_sign_in()
    assert await pick == (["antigravity/default", "antigravity/pro"], [])
    await send
    # The listing, then the message's own session, which finds somebody signed in.
    assert clis.starts == 2


@pytest.mark.parametrize("end", ["cancel", "signed_out", "broken"])
async def test_a_send_after_an_unfinished_sign_in_starts_nothing(clis: _Clis, tmp_path: Path, end: str) -> None:
    """The user can stop the sign-in, and the message that waited for it asks to be sent again.

    Args:
        clis: The fake CLIs.
        tmp_path: The chat's folder.
        end: How the sign-in ends.
    """
    clis.sign("slow")
    pick = asyncio.create_task(_menu("?provider=antigravity"))
    await clis.started(1)
    send = asyncio.create_task(_send(tmp_path))
    await asyncio.sleep(0.3)
    if end != "cancel":
        clis.finish_sign_in(end)
    else:
        app = FastAPI()
        app.include_router(create_local_runtime_router())
        bypass_auth(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.delete("/local/host-cli/antigravity/listing")).status_code == 204
    with pytest.raises(ServiceError) as refused:
        await send
    assert refused.value.code == "agent.cli.sign_in_unfinished"
    assert (await pick)[0] == ["antigravity/default"]
    assert clis.starts == 1
    # The next message is a new user action.
    clis.sign("signed_in")
    await _send(tmp_path)
    assert clis.starts == 2


@pytest.mark.parametrize("state", ["signed_out", "broken"])
async def test_the_first_failed_subagent_ends_antigravity_for_the_others(
    clis: _Clis, tmp_path: Path, state: str
) -> None:
    """After a sign-out outside Skynet, subagents that run together start ``agy`` once, and later ones never.

    Args:
        clis: The fake CLIs.
        tmp_path: Holds the subagents' folders.
        state: How ``agy`` fails.
    """
    await _signed_out_elsewhere(clis)
    clis.sign(state)
    folders = [tmp_path / name for name in ("a", "b", "c")]
    for folder in folders:
        folder.mkdir()
    results = await asyncio.gather(*(_send(folder, by_agent=True) for folder in folders), return_exceptions=True)
    assert all(isinstance(result, ServiceError) for result in results)
    assert clis.starts == 2
    assert "antigravity/pro" not in await _subagent_call()
    with pytest.raises(ServiceError, match="does not know that Antigravity is signed in"):
        await _send(folders[0], by_agent=True)
    assert clis.starts == 2


async def test_a_sign_out_that_a_turn_meets_leaves_no_cached_antigravity(clis: _Clis, tmp_path: Path) -> None:
    """A user's turn that needs a sign-in drops the models from the subagents, also from the cached list.

    Args:
        clis: The fake CLIs.
        tmp_path: The chat's folder.
    """
    await _signed_out_elsewhere(clis)
    assert "antigravity/pro" in await _turn()
    with pytest.raises(ServiceError) as refused:
        await _send(tmp_path)
    # The app marks its own list with this, so it starts nothing to learn it.
    assert (refused.value.code, refused.value.params) == _SIGNED_OUT
    assert str(refused.value) == "Antigravity could not answer: Authentication required"
    assert "antigravity/pro" not in await _turn()
    assert "antigravity/pro" not in await _turn("antigravity/pro")
    assert (await _menu())[1] == ["antigravity"]
    assert clis.starts == 2


async def test_a_turn_that_opens_ends_only_a_known_sign_out(clis: _Clis, tmp_path: Path) -> None:
    """A message that signs the user in clears "signed out", and a later one keeps the listed models.

    Args:
        clis: The fake CLIs.
        tmp_path: The chat's folder.
    """
    assert (await _menu("?provider=antigravity"))[1] == ["antigravity"]
    clis.sign("signed_in")
    await _send(tmp_path)
    assert (await _menu())[1] == []
    await _menu("?provider=antigravity")
    await _send(tmp_path)
    assert "antigravity/pro" in (await _menu())[0]


@pytest.mark.parametrize(
    ("state", "answers"), [("session_gone", True), ("resume_signed_out", False), ("prompt_signed_out", False)]
)
async def test_a_session_that_cannot_go_on_starts_no_second_process(
    clis: _Clis, tmp_path: Path, state: str, answers: bool
) -> None:
    """One message starts ``agy`` once, also when its old session is gone or it asks for a sign-in.

    Args:
        clis: The fake CLIs.
        tmp_path: The chat's folder.
        state: How ``agy`` answers the resume or the prompt.
        answers: Whether the message then runs in a new session.
    """
    clis.sign("signed_in")
    await _send(tmp_path)
    clis.sign(state)
    if answers:
        await _send(tmp_path)
    else:
        with pytest.raises(ServiceError) as refused:
            await _send(tmp_path)
        assert (refused.value.code, refused.value.params) == _SIGNED_OUT
    assert clis.starts == 2


@pytest.mark.parametrize("state", ["broken", "prompt_failed"])
async def test_a_failure_that_is_no_sign_out_has_no_code(clis: _Clis, tmp_path: Path, state: str) -> None:
    """``agy`` that stops or refuses the prompt says nothing about the sign-in, so the app must not show "signed out".

    Args:
        clis: The fake CLIs.
        tmp_path: The chat's folder.
        state: How ``agy`` fails.
    """
    clis.sign(state)
    with pytest.raises(ServiceError) as refused:
        await _send(tmp_path)
    assert refused.value.code is None
    assert clis.starts == 1


async def test_a_deleted_chat_ends_the_sign_in_of_its_message(clis: _Clis) -> None:
    """An interrupt during the sign-in ends ``agy``, not only its prompt.

    Args:
        clis: The fake CLIs.
    """
    clis.sign("slow")
    provider = antigravity.PROVIDER.create()
    listing = asyncio.create_task(provider.list_models())
    await clis.started(1)
    await provider.interrupt()
    assert await asyncio.wait_for(listing, 5) == []


async def test_a_turn_gets_no_codex_models_of_another_account(clis: _Clis) -> None:
    """The cached list is of the default account; a chat on another account gets only what is known for that one.

    Args:
        clis: The fake CLIs.
    """
    work = cli_accounts.add("codex-cli").id
    await _turn()
    await _warmed()
    engine = cast(Any, object())
    menu = local_model_menu.local_menu_models
    assert [row.value for row in await menu(engine, "u", fresh_cli=False)] == ["codex-cli/main"]
    assert await menu(engine, "u", fresh_cli=False, accounts={"codex-cli": work}) == []
    await _menu(f"?provider=codex-cli&codex_account={work}")
    rows = await menu(engine, "u", fresh_cli=False, accounts={"codex-cli": work})
    assert [row.value for row in rows] == [f"codex-cli/{work}"]
