"""Tests for the Mac app's provider choices and the composer's T3 show rule."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.routers.local_runtime import create_local_runtime_router
from core.api.tests.conftest import bypass_auth
from core.config import settings
from core.local import cli_accounts
from core.local.chat_providers import acp_registry, codex, kept_clis, provider_choices, registry
from core.local.chat_providers.base import ChatMode, ProviderModel, SignedOutModels
from core.local.chat_providers.provider_choices import ProviderChoice
from core.local.tests.test_cli_accounts import pause


class _FakeCli:
    """A built-in CLI provider with a fixed install state."""

    capabilities = frozenset({"steer"})

    def __init__(self, provider_id: str, installed: bool) -> None:
        """Build the fake.

        Args:
            provider_id: The provider id.
            installed: Whether its binary is found.
        """
        self.provider_id = provider_id
        self.label = provider_id.title()
        self.binary = provider_id
        self._installed = installed

    def available(self) -> bool:
        """Return the fixed install state.

        Returns:
            Whether the binary is found.
        """
        return self._installed

    async def list_models(self) -> list[ProviderModel]:
        """Return one model.

        Returns:
            The models.
        """
        return [ProviderModel("m", "Model")]

    def create(self) -> Any:
        """Never called in these tests."""
        raise NotImplementedError


class _FakeAgent(acp_registry.RegistryProviderFactory):
    """A registry agent with a fixed install state and no catalog."""

    def __init__(
        self,
        agent_id: str,
        installed: bool,
        available: bool = True,
        any_version: bool | None = None,
        website: Any = None,
    ) -> None:
        """Build the fake.

        Args:
            agent_id: The registry id.
            installed: Whether Skynet installed its current version.
            available: Whether its runner is on this host.
            any_version: Whether Skynet installed any version; ``None`` follows ``installed``.
            website: The raw registry ``website`` value.
        """
        self.provider_id = f"acp:{agent_id}"
        self.label = agent_id.title()
        self.binary = agent_id
        self.capabilities = frozenset()
        self._installed = installed
        self._any_version = installed if any_version is None else any_version
        self._available = available
        self._id = agent_id
        self._website = website

    def available(self) -> bool:
        """Return the fixed runner state.

        Returns:
            Whether the runner is found.
        """
        return self._available

    def installed(self) -> bool:
        """Return the fixed install state.

        Returns:
            Whether Skynet installed it.
        """
        return self._installed

    def installed_any_version(self) -> bool:
        """Return the fixed install state of any version.

        Returns:
            Whether Skynet installed some version of it.
        """
        return self._any_version

    def agent(self) -> dict[str, Any] | None:
        """Return a registry entry.

        Returns:
            The entry.
        """
        return {"id": self._id, "name": self.label, "description": f"The {self._id} agent.", "website": self._website}

    async def list_models(self) -> list[ProviderModel]:
        """Return the default model.

        Returns:
            The models.
        """
        return [ProviderModel("default", "Default")]


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the registry at a temporary state folder and fake providers.

    Args:
        tmp_path: The test folder.
        monkeypatch: The pytest monkeypatch.

    Returns:
        The choices file.
    """
    monkeypatch.setattr(registry.settings, "local_state_dir", str(tmp_path))
    fakes = [
        _FakeCli("claude-code", True),
        _FakeCli("kiro", False),
        _FakeAgent("goose", False),
        _FakeAgent("devin", True),
    ]
    monkeypatch.setattr(registry, "PROVIDERS", {p.provider_id: p for p in fakes})
    own_plan = frozenset({"goose", "devin", "norunner", "bumped", "site"})
    monkeypatch.setattr(provider_choices, "OWN_PLAN_AGENT_IDS", own_plan)

    async def no_refresh() -> None:
        """Skip the registry fetch."""

    monkeypatch.setattr(registry, "_refresh", no_refresh)
    return provider_choices.choices_path(str(tmp_path))


def test_shows_follows_t3() -> None:
    """A built-in CLI shows by default; a registry agent shows once added or installed."""
    assert provider_choices.shows(None, registry_agent=False, installed=False)
    assert not provider_choices.shows(None, registry_agent=True, installed=False)
    assert provider_choices.shows(None, registry_agent=True, installed=True)
    assert provider_choices.shows(ProviderChoice(enabled=True), registry_agent=True, installed=False)
    assert not provider_choices.shows(ProviderChoice(enabled=False, removed=True), registry_agent=True, installed=True)


def test_load_and_save_round_trip(tmp_path: Path) -> None:
    """Saved choices read back; a broken file reads as none.

    Args:
        tmp_path: The test folder.
    """
    path = provider_choices.choices_path(str(tmp_path))
    assert provider_choices.load(path) == {}
    provider_choices.save_choice(path, "kiro", ProviderChoice(enabled=False, label="Work", removed=True))
    provider_choices.save_choice(path, "acp:goose", ProviderChoice())
    assert provider_choices.load(path) == {
        "kiro": ProviderChoice(enabled=False, label="Work", removed=True),
        "acp:goose": ProviderChoice(),
    }
    provider_choices.remove_choice(path, "kiro")
    assert list(provider_choices.load(path)) == ["acp:goose"]
    path.write_text("not json", encoding="utf-8")
    assert provider_choices.load(path) == {}
    assert provider_choices.load(None) == {}


def test_overlapping_saves_keep_every_choice(tmp_path: Path) -> None:
    """Saves on parallel worker threads do not drop each other's choice.

    Args:
        tmp_path: The test folder.
    """
    path = provider_choices.choices_path(str(tmp_path))
    ids = [f"acp:agent-{n}" for n in range(40)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda provider_id: provider_choices.save_choice(path, provider_id, ProviderChoice()), ids))
    assert sorted(provider_choices.load(path)) == sorted(ids)


def test_installed_any_version(tmp_path: Path) -> None:
    """An older install still counts; a failed package install does not.

    Args:
        tmp_path: The test folder.
    """
    catalog = acp_registry.Catalog(tmp_path)
    agent = {"id": "goose", "version": "2.0.0"}
    assert not catalog.installed_any_version(agent)
    (catalog.tools_dir / "goose" / "1.0.0" / "npm" / "lib").mkdir(parents=True)
    assert not catalog.installed_any_version(agent)
    command = catalog.tools_dir / "goose" / "1.0.0" / "npm" / "bin" / "goose"
    command.parent.mkdir()
    command.touch()
    assert catalog.installed_any_version(agent)
    odd = catalog.tools_dir / "goose" / "1.1.0%2Bbuild" / "darwin-aarch64" / "goose"
    odd.parent.mkdir(parents=True)
    odd.touch()
    assert catalog.installed_versions(agent) == {"1.0.0", "1.1.0+build"}
    binary = catalog.tools_dir / "devin" / "1.0.0" / "darwin-aarch64" / "devin"
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert catalog.installed_any_version({"id": "devin", "version": "2.0.0"})


async def test_uninstall_deletes_only_what_skynet_installed(tmp_path: Path) -> None:
    """Every version of the agent goes; other agents, a user's own agent and odd ids keep their files.

    Args:
        tmp_path: The test folder.
    """
    catalog = acp_registry.Catalog(tmp_path)
    for name in ("goose/1.0.0", "goose/2.0.0", "devin/1.0.0", "local-mine/1.0.0"):
        (catalog.tools_dir / name).mkdir(parents=True)
    for agent_id in ("goose", "local-mine", "..", "../acp-tools", "absent"):
        await catalog.uninstall(agent_id)
    assert sorted(entry.name for entry in catalog.tools_dir.iterdir()) == ["devin", "local-mine"]


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("fails", [False, True])
def test_the_remove_route_deletes_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fails: bool
) -> None:
    """After the processes ended the program goes, and the answer says when files stay.

    Args:
        tmp_path: The test folder.
        monkeypatch: The pytest monkeypatch.
        fails: Whether the files cannot be deleted.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    catalog = acp_registry.Catalog(tmp_path)
    monkeypatch.setattr(acp_registry, "default_catalog", lambda: catalog)
    folder = catalog.tools_dir / "devin" / "1.0.0"
    folder.mkdir(parents=True)
    ended: list[bool] = []

    async def retire(provider_id: str) -> None:
        """Record whether the program is still there when its processes end."""
        ended.append(folder.is_dir())

    monkeypatch.setattr(kept_clis, "retire_provider", retire)
    if fails:
        monkeypatch.setattr(acp_registry.shutil, "rmtree", Mock(side_effect=PermissionError))
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    answer = TestClient(app).delete("/local/host-cli/providers/acp:devin")
    assert (answer.status_code, answer.json()["files_left"], folder.is_dir(), ended) == (200, fails, fails, [True])


def test_clean_label() -> None:
    """Labels are trimmed, blank means none, and a long one is refused."""
    assert provider_choices.clean_label("  Work ") == "Work"
    assert provider_choices.clean_label("   ") is None
    assert provider_choices.clean_label(None) is None
    with pytest.raises(ValueError):
        provider_choices.clean_label("x" * 65)


def test_matches_every_word() -> None:
    """The registry search needs every word in the id, name or description."""
    agent = {"id": "goose", "name": "Goose", "description": "An open agent by Block."}
    assert provider_choices.matches(agent, "")
    assert provider_choices.matches(agent, "goose block")
    assert not provider_choices.matches(agent, "goose cursor")


@pytest.mark.usefixtures("state")
async def test_the_codex_models_are_the_chats_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plan decides the Codex models, so the menu asks with the chat's account.

    Args:
        monkeypatch: Replaces the Codex provider's lists.
    """
    monkeypatch.setitem(registry.PROVIDERS, "codex-cli", codex.PROVIDER)

    async def listed(account: str | None = None) -> list[ProviderModel]:
        """List one model named after the account.

        Args:
            account: The account asked for.

        Returns:
            The model.
        """
        return [ProviderModel(id=account or "default", label="Model")]

    monkeypatch.setattr(codex.PROVIDER, "available", lambda: True)
    monkeypatch.setattr(codex.PROVIDER, "list_models", listed)
    monkeypatch.setattr(codex.PROVIDER, "list_account_models", listed)
    values = [row["value"] for row in await registry.host_cli_models({"codex-cli": "work"})]
    assert "codex-cli/work" in values
    assert "codex-cli/default" in [row["value"] for row in await registry.host_cli_models()]


async def test_models_show_only_installed_and_added(state: Path) -> None:
    """The composer lists installed CLIs and added or installed agents, with the user's label.

    Args:
        state: The choices file.
    """
    rows = await registry.host_cli_models()
    assert sorted({row["provider"] for row in rows}) == ["acp:devin", "claude-code"]
    await registry.save_provider("acp:goose", enabled=True, label="My Goose")
    rows = await registry.host_cli_models()
    assert {row["provider"]: row["provider_label"] for row in rows} == {
        "claude-code": "Claude-Code",
        "acp:goose": "My Goose",
        "acp:devin": "Devin",
    }
    assert provider_choices.load(state)["acp:goose"].label == "My Goose"


async def test_the_listing_names_the_signed_out_clis(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signed-out CLI keeps its rows for the model menu and is named beside them, with the user's label.

    Args:
        state: The choices file.
        monkeypatch: Signs the fake CLI out.
    """
    assert (await registry.host_cli_listing())[1] == []
    signed_out = AsyncMock(return_value=SignedOutModels([ProviderModel("m", "Model")]))
    monkeypatch.setattr(registry.PROVIDERS["claude-code"], "list_models", signed_out)
    await registry.save_provider("claude-code", enabled=True, label="Work Claude")
    rows, out = await registry.host_cli_listing()
    assert rows == await registry.host_cli_models()
    assert "claude-code/m" in {row["value"] for row in rows}
    assert out == [{"provider": "claude-code", "provider_label": "Work Claude"}]


async def test_the_listing_asks_the_sign_in_of_the_chats_claude_account(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One signed-out Claude account does not take the Claude models from a chat on another account.

    Args:
        state: The choices file.
        tmp_path: Holds the accounts.
        monkeypatch: Signs only the added account in.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "accounts"))
    work = cli_accounts.add("claude-code").id
    signed_in = cli_accounts.folder_env("claude-code", work)

    async def list_account_models(folder: dict[str, str]) -> list[ProviderModel]:
        """List one model.

        Args:
            folder: The account's folder variable.

        Returns:
            The model, marked as signed out for each other account.
        """
        models = [ProviderModel("m", "Model")]
        return models if folder == signed_in else SignedOutModels(models)

    provider = registry.PROVIDERS["claude-code"]
    monkeypatch.setattr(provider, "list_models", lambda: list_account_models({}))
    monkeypatch.setattr(provider, "list_account_models", list_account_models, raising=False)

    async def signed_out(account: str | None) -> list[str]:
        """Return the signed-out CLIs for a chat.

        Args:
            account: The chat's Claude account.

        Returns:
            The provider ids.
        """
        return [row["provider"] for row in (await registry.host_cli_listing(None, account))[1]]

    assert await signed_out(work) == []
    assert await signed_out(cli_accounts.FIRST) == ["claude-code"]
    assert await signed_out(None) == ["claude-code"]
    # A chat with no account of its own uses the default, and keeps its own account when the user pauses it.
    cli_accounts.reorder("claude-code", [work, cli_accounts.FIRST])
    assert await signed_out(None) == []
    cli_accounts.reorder("claude-code", [cli_accounts.FIRST, work])
    pause("claude-code", work)
    assert await signed_out(work) == []


async def test_the_listing_offers_only_efforts_that_a_request_accepts(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ultra`` and ``persistent`` are offered as the CLI reports them. A level that the request schema refuses is not.

    Args:
        state: The choices file.
        monkeypatch: Gives the fake CLI its levels.
    """
    levels = ("low", "medium", "max", "ultra", "persistent", "unheard")
    listed = AsyncMock(return_value=[ProviderModel("m", "Model", efforts=levels)])
    monkeypatch.setattr(registry.PROVIDERS["claude-code"], "list_models", listed)
    rows = {row["value"]: row["reasoning_efforts"] for row in await registry.host_cli_models()}
    assert rows["claude-code/m"] == ["low", "medium", "max", "ultra", "persistent"]


async def test_the_listing_offers_only_what_each_model_takes(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row names the model's own modes, and Fast only for a model that takes it.

    Args:
        state: The choices file.
        monkeypatch: Gives the fake CLI its features and models.
    """
    provider = registry.PROVIDERS["claude-code"]
    listed = [
        ProviderModel("quick", "Quick"),
        ProviderModel("slow", "Slow", fast=False, modes=(ChatMode.SUPERVISED, ChatMode.FULL_ACCESS)),
    ]
    monkeypatch.setattr(provider, "capabilities", frozenset({"fast_mode", "steer"}))
    monkeypatch.setattr(provider, "list_models", AsyncMock(return_value=listed))
    rows = {row["value"]: row for row in await registry.host_cli_models()}
    assert rows["claude-code/quick"]["capabilities"] == ["fast_mode", "steer"]
    assert rows["claude-code/quick"]["modes"] == [mode.value for mode in ChatMode]
    assert rows["claude-code/slow"]["capabilities"] == ["steer"]
    assert rows["claude-code/slow"]["modes"] == ["supervised", "full_access"]


async def test_provider_list_and_registry_search(state: Path) -> None:
    """The list has every built-in CLI and only added or installed agents; the search has all.

    Args:
        state: The choices file.
    """
    listed = {entry["id"]: entry for entry in await registry.provider_list()}
    assert sorted(listed) == ["acp:devin", "claude-code", "kiro"]
    assert listed["claude-code"]["installed"]
    assert listed["claude-code"]["enabled"]
    assert listed["claude-code"]["login_command"] == "claude auth login"
    assert not listed["kiro"]["installed"]
    assert listed["kiro"]["install_url"] == "https://kiro.dev"
    found = await registry.registry_agents("goose")
    assert [(row["id"], row["added"]) for row in found] == [("acp:goose", False)]
    await registry.save_provider("acp:goose", enabled=True, label=None)
    assert (await registry.registry_agents("goose"))[0]["added"]
    assert "acp:goose" in {entry["id"] for entry in await registry.provider_list()}
    await registry.remove_provider("acp:goose")
    assert "acp:goose" not in {entry["id"] for entry in await registry.provider_list()}


async def test_registry_search_hides_agents_that_cannot_work(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The search offers only the agents whose runner is on this host and that take the user's own plan.

    Args:
        state: The choices file.
        monkeypatch: The pytest monkeypatch.
    """
    monkeypatch.setitem(registry.PROVIDERS, "acp:norunner", _FakeAgent("norunner", False, available=False))
    monkeypatch.setitem(registry.PROVIDERS, "acp:keys-only", _FakeAgent("keys-only", False))
    assert [row["id"] for row in await registry.registry_agents("")] == ["acp:goose", "acp:devin"]


async def test_version_bump_keeps_an_installed_agent_found(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent Skynet installed in an older version stays listed as installed, so the tour keeps it.

    Args:
        state: The choices file.
        monkeypatch: The pytest monkeypatch.
    """
    monkeypatch.setitem(registry.PROVIDERS, "acp:bumped", _FakeAgent("bumped", False, any_version=True))
    listed = {entry["id"]: entry for entry in await registry.provider_list()}
    assert listed["acp:bumped"]["installed"]
    # The search still says the current version needs an install.
    assert [(row["id"], row["installed"]) for row in await registry.registry_agents("bumped")] == [
        ("acp:bumped", False)
    ]


@pytest.mark.parametrize(
    ("website", "expected"),
    [("https://example.com/agent", "https://example.com/agent"), ("javascript:alert(1)", None), ({}, None)],
)
async def test_registry_website_is_https_only(
    state: Path, monkeypatch: pytest.MonkeyPatch, website: Any, expected: str | None
) -> None:
    """Only an HTTPS registry website becomes an install link, because the UI renders it as a link.

    Args:
        state: The choices file.
        monkeypatch: The pytest monkeypatch.
        website: The raw registry ``website`` value.
        expected: The install link the rows must carry.
    """
    monkeypatch.setitem(registry.PROVIDERS, "acp:site", _FakeAgent("site", True, website=website))
    listed = {entry["id"]: entry for entry in await registry.provider_list()}
    assert listed["acp:site"]["install_url"] == expected
    assert [row["install_url"] for row in await registry.registry_agents("site")] == [expected]


@pytest.mark.parametrize("enabled", [None, True, False])
async def test_removed_agent_stays_away_while_installed(state: Path, enabled: bool | None) -> None:
    """Remove hides an installed agent until the user adds it again.

    Args:
        state: The choices file.
        enabled: The choice before the remove, or ``None`` for no choice.
    """
    if enabled is not None:
        await registry.save_provider("acp:devin", enabled=enabled, label=None)
    await registry.remove_provider("acp:devin")
    assert "acp:devin" not in {entry["id"] for entry in await registry.provider_list()}
    assert "acp:devin" not in {row["provider"] for row in await registry.host_cli_models()}
    assert [(row["id"], row["added"]) for row in await registry.registry_agents("devin")] == [("acp:devin", False)]
    await registry.save_provider("acp:devin", enabled=True, label=None)
    assert "acp:devin" in {entry["id"] for entry in await registry.provider_list()}
    assert "acp:devin" in {row["provider"] for row in await registry.host_cli_models()}


async def test_save_refuses_unknown_provider(state: Path) -> None:
    """An unknown id and a long label are refused; remove refuses an unknown built-in id.

    Args:
        state: The choices file.
    """
    with pytest.raises(KeyError):
        await registry.save_provider("cursor", enabled=True, label=None)
    with pytest.raises(ValueError):
        await registry.save_provider("kiro", enabled=True, label="x" * 65)
    with pytest.raises(KeyError):
        await registry.remove_provider("cursor")
    await registry.remove_provider("acp:gone")


async def test_save_loads_the_registry_for_an_agent_it_does_not_know_yet(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart, a save for a registry agent loads the index first instead of refusing the id.

    Args:
        state: The choices file.
        monkeypatch: The pytest monkeypatch.
    """
    refreshes: list[int] = []

    async def refresh() -> None:
        """Add the agent, as a fresh index does."""
        refreshes.append(1)
        registry.PROVIDERS.setdefault("acp:late", _FakeAgent("late", False))

    monkeypatch.setattr(registry, "_refresh", refresh)
    await registry.save_provider("acp:late", enabled=True, label=None)
    assert provider_choices.load(state)["acp:late"].enabled
    await registry.save_provider("claude-code", enabled=True, label=None)
    assert len(refreshes) == 1


def test_provider_routes_are_local_only(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The provider routes answer 404 outside local mode, and list, add and remove inside it.

    Args:
        state: The choices file.
        monkeypatch: The pytest monkeypatch.
    """
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    client = TestClient(app)
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get("/local/host-cli/providers").status_code == 404
    assert client.put("/local/host-cli/providers/acp:goose", json={}).status_code == 404

    monkeypatch.setattr(settings, "local_mode", True)
    assert "acp:goose" not in {p["id"] for p in client.get("/local/host-cli/providers").json()["providers"]}
    assert [
        a["id"] for a in client.get("/local/host-cli/providers/registry", params={"query": "go"}).json()["agents"]
    ] == ["acp:goose"]
    added = client.put("/local/host-cli/providers/acp:goose", json={"enabled": True, "label": "Work"})
    assert {p["id"]: p["label"] for p in added.json()["providers"]}["acp:goose"] == "Work"
    assert client.put("/local/host-cli/providers/cursor", json={}).status_code == 404
    assert client.put("/local/host-cli/providers/kiro", json={"label": "x" * 65}).status_code == 422
    assert client.delete("/local/host-cli/providers/cursor").status_code == 404
    removed = client.delete("/local/host-cli/providers/acp:goose")
    assert "acp:goose" not in {p["id"] for p in removed.json()["providers"]}


def test_the_user_adds_and_removes_an_agent_by_its_command(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route saves the command and its literal arguments, and a removal forgets them.

    Args:
        state: The choices file.
        monkeypatch: The pytest monkeypatch.
    """
    catalog = acp_registry.Catalog(state.parent / "catalog")
    monkeypatch.setattr(acp_registry, "default_catalog", lambda: catalog)

    async def refresh() -> None:
        """Add the catalog's agents, without the registry fetch."""
        for provider in acp_registry.providers(catalog):
            registry.PROVIDERS.setdefault(provider.provider_id, provider)

    monkeypatch.setattr(registry, "_refresh", refresh)
    program = state.parent / "my-agent"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    client = TestClient(app)
    path = "/local/host-cli/providers/local-agents"
    body = {"name": "My Agent", "command": str(program), "args": ["--acp", "$HOME; ls"]}
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.post(path, json=body).status_code == 404
    assert catalog.local_agents() == []

    monkeypatch.setattr(settings, "local_mode", True)
    added = client.post(path, json=body).json()
    assert added["id"] == "acp:local-my-agent"
    assert {p["id"]: p["name"] for p in added["providers"]}["acp:local-my-agent"] == "My Agent"
    assert catalog.local_agents()[0]["distribution"]["local"]["args"] == body["args"]
    refused = client.post(path, json={**body, "command": str(program) + "-gone"})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "local_command")
    refused = client.post(path, json={**body, "name": " "})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "local_agent")

    left = client.delete("/local/host-cli/providers/acp:local-my-agent").json()["providers"]
    assert "acp:local-my-agent" not in {p["id"] for p in left}
    assert catalog.local_agents() == []


def test_every_built_in_cli_has_an_install_link() -> None:
    """Add provider can link to the install page of each built-in CLI."""
    assert set(registry.PROVIDERS) <= set(provider_choices.INSTALL_URLS)


def test_a_program_that_goes_away_is_not_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user can delete their own agent between the search and the look at its file.

    Args:
        tmp_path: The test folder.
        monkeypatch: Gives the path of a program that is gone.
    """
    catalog = acp_registry.Catalog(tmp_path)
    monkeypatch.setattr(catalog, "installed_command", lambda _agent: tmp_path / "gone")
    assert catalog.installed_versions({"id": "x", "version": "1", "distribution": {"local": {}}}) == set()
