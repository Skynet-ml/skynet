"""Tests for the routes that make chats from the sessions of the user's own CLIs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...config import settings
from ...local import cli_accounts, wsl_engine
from ...local.chat_providers import acp_registry, provider_choices
from ...local.chat_providers.acp import AcpError
from ...local.cli_accounts import FIRST
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...local.session_import import CliSession, SessionMessage
from ...local.t3.client import T3DisconnectedError, T3UnsupportedError
from ...local.tests.fake_wsl import turn_on
from ...platform_compat import IS_WINDOWS
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE, read_session_start
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..routers import local_session_import
from ..routers.local_session_import import create_local_session_import_router
from .test_agent_history_router import _ALICE, _client, _MemStore

_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _session(session_id: str) -> CliSession:
    """Build a session of Claude Code.

    Args:
        session_id: The session's id.

    Returns:
        The session.
    """
    messages = [SessionMessage("user", "Fix it", _AT), SessionMessage("assistant", "Fixed", _AT.replace(second=6))]
    return CliSession("claude-code", FIRST, session_id, session_id, "Fix it", "claude-x", _AT, 2, messages)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set up local mode with a picked folder that has two Claude Code sessions.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Returns:
        The folder.
    """
    state = tmp_path / "state"
    state.mkdir()
    path = (tmp_path / "project").resolve()
    path.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(path)]))
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(state))

    def fake_list(
        root: Path, taken: set[tuple[str, str]], only: set[tuple[str, str, str]] | None = None
    ) -> list[CliSession]:
        """List the two sessions with the reader's filters.

        Args:
            root: The folder.
            taken: The sessions that Skynet has.
            only: The picked sessions.

        Returns:
            The sessions.
        """
        assert root == path
        return [
            each
            for each in (_session("one"), _session("two"))
            if (each.provider, each.resume_id) not in taken
            and (only is None or (each.provider, each.account, each.id) in only)
        ]

    monkeypatch.setattr(local_session_import, "list_sessions", fake_list)
    return path


@pytest.fixture
def cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put Cursor in the list of known agents, with nothing installed.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.
    """
    agent = {"id": "cursor", "name": "Cursor", "version": "1.0.0"}
    factory = acp_registry.RegistryProviderFactory(acp_registry.Catalog(tmp_path), agent)
    monkeypatch.setitem(local_session_import.registry.PROVIDERS, "acp:cursor", factory)


@pytest.fixture
def cursor_on(cursor: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make Cursor an installed agent, which is on without a saved choice.

    Args:
        cursor: The known agent.
        monkeypatch: Pytest's patcher.
    """
    for name in ("installed", "installed_any_version"):
        monkeypatch.setattr(acp_registry.RegistryProviderFactory, name, lambda _self: True)


def _app() -> tuple[TestClient, _MemStore]:
    """Mount the routes on a fresh store.

    Returns:
        The client and its store.
    """
    client, store = _client(_ALICE)
    cast("FastAPI", client.app).include_router(create_local_session_import_router(job_store=store))
    return client, store


def _import(client: TestClient, folder: Path, *ids: str) -> list[str]:
    """Import sessions.

    Args:
        client: The client.
        folder: The folder.
        ids: The sessions' ids.

    Returns:
        The ids of the new chats.
    """
    picks = [{"provider": "claude-code", "account": FIRST, "id": each} for each in ids]
    response = client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": picks})
    assert response.status_code == 200, response.text
    return response.json()["imported"]


def _listed(client: TestClient, folder: Path) -> list[str]:
    """List the ids of the sessions that can be imported.

    Args:
        client: The client.
        folder: The folder.

    Returns:
        The ids.
    """
    response = client.get("/local/cli-sessions", params={"path": str(folder)})
    assert response.status_code == 200, response.text
    return [each["id"] for each in response.json()["sessions"]]


def test_an_imported_chat_continues_the_same_session(folder: Path) -> None:
    """The chat has the messages and the folder, and its next turn resumes the CLI's own session."""
    client, store = _app()

    [chat_id] = _import(client, folder, "one")

    with store._session_factory() as db:
        [row] = db.query(AgentConversationModel).all()
        assert (row.id, row.username, row.title) == (chat_id, "alice", "Fix it")
        assert (row.repo_provider, row.repo_path) == ("local", str(folder))
        rows = db.query(AgentMessageModel).order_by(AgentMessageModel.created_at).all()
        assert [(each.role, each.content, each.model) for each in rows] == [
            ("user", "Fix it", None),
            ("assistant", "Fixed", "claude-code/claude-x"),
        ]
    chat_folder = local_workspace(chat_id)
    start = read_session_start(chat_folder / CLI_SESSION_FILE, "claude-code", folder, FIRST)
    assert (start.resume_id, start.fork_rollback, start.owes_history) == ("one", None, False)
    assert cli_accounts.recorded("claude-code", chat_folder) == FIRST


def test_a_session_is_imported_once(folder: Path) -> None:
    """An imported session leaves the list, also after its chat moved to another session."""
    client, store = _app()
    assert _listed(client, folder) == ["one", "two"]

    [chat_id] = _import(client, folder, "one")
    (local_workspace(chat_id) / CLI_SESSION_FILE).unlink()

    assert _listed(client, folder) == ["two"]
    assert _import(client, folder, "one") == []
    with store._session_factory() as db:
        assert db.query(AgentConversationModel).count() == 1


def test_sessions_of_skynets_chats_and_helpers_do_not_show(folder: Path) -> None:
    """The session files of a chat and of its helper name sessions that Skynet made."""
    client, _store = _app()
    for place, resume_id in ((local_workspace("chat"), "one"), (local_workspace("chat") / "helpers/h", "two")):
        place.mkdir(parents=True)
        (place / CLI_SESSION_FILE).write_text(json.dumps({"provider": "claude-code", "resume_id": resume_id}))

    assert _listed(client, folder) == []


def test_a_failed_import_leaves_nothing(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the second chat fails, the first one goes too, with its folder."""
    client, store = _app()
    remember = cli_accounts.remember
    calls: list[str] = []

    def fail_second(provider: str, account: str, chat_folder: Path | None) -> None:
        """Fail for the second chat.

        Args:
            provider: The CLI.
            account: The account.
            chat_folder: The chat's folder.
        """
        calls.append(provider)
        if len(calls) == 2:
            raise OSError("disk full")
        remember(provider, account, chat_folder)

    monkeypatch.setattr(cli_accounts, "remember", fail_second)

    with pytest.raises(OSError, match="disk full"):
        _import(client, folder, "one", "two")

    with store._session_factory() as db:
        assert db.query(AgentConversationModel).count() == 0
    assert _listed(client, folder) == ["one", "two"]
    assert not list(local_workspace("chat").parent.glob("*"))


def test_the_routes_need_local_mode_and_a_picked_folder(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another folder is refused, and a hosted server does not have the routes."""
    client, _store = _app()
    refused = client.get("/local/cli-sessions", params={"path": str(folder.parent)})
    assert (refused.status_code, refused.json()["code"]) == (400, "local.folder_not_picked")

    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get("/local/cli-sessions", params={"path": str(folder)}).status_code == 404


@pytest.mark.usefixtures("cursor_on")
def test_an_acp_cli_lists_and_gives_its_sessions_on_request(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a request that names an ACP CLI starts it, and a picked session becomes a chat.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    long_id = "s" * 1024
    asked: list[tuple[str, set[tuple[str, str, str]] | None]] = []

    async def fake_acp(
        provider: str, root: Path, taken: set[tuple[str, str]], only: set[tuple[str, str, str]] | None = None
    ) -> list[CliSession]:
        """List one session of the CLI with the reader's filter.

        Args:
            provider: The CLI.
            root: The folder.
            taken: The sessions that Skynet has.
            only: The picked sessions.

        Returns:
            The session, or none when it is a chat already.
        """
        assert root == folder
        asked.append((provider, only))
        if (provider, long_id) in taken:
            return []
        messages = [SessionMessage("user", "Fix it", _AT)]
        return [CliSession(provider, FIRST, long_id, long_id, "Fix it", None, _AT, 0, messages)]

    monkeypatch.setattr(local_session_import, "list_acp_sessions", fake_acp)
    client, _ = _app()
    assert _listed(client, folder) == ["one", "two"]
    assert asked == []
    query = {"path": str(folder), "provider": "acp:cursor"}
    assert [each["id"] for each in client.get("/local/cli-sessions", params=query).json()["sessions"]] == [long_id]

    picks = [{"provider": "acp:cursor", "account": FIRST, "id": long_id}]
    imported = client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": picks}).json()
    [chat] = imported["imported"]
    assert asked == [("acp:cursor", None), ("acp:cursor", {("acp:cursor", FIRST, long_id)})]
    assert json.loads((local_workspace(chat) / CLI_SESSION_FILE).read_text())["resume_id"] == long_id
    assert client.get("/local/cli-sessions", params=query).json()["sessions"] == []


def test_an_acp_cli_that_fails_gives_a_clear_error(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer names the CLI and not the internal error.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """

    async def fail(*args: object, **options: object) -> list[CliSession]:
        """Fail as a CLI that does not start.

        Args:
            *args: Unused.
            **options: Unused.

        Raises:
            AcpError: Always.
        """
        raise AcpError("secret detail")

    monkeypatch.setattr(local_session_import, "list_acp_sessions", fail)
    monkeypatch.setitem(local_session_import.registry.PROVIDERS, "acp:cursor", SimpleNamespace(label="Grok Build"))
    client, _ = _app()
    query = {"path": str(folder), "provider": "acp:cursor"}
    picks = [{"provider": "acp:cursor", "account": FIRST, "id": "one"}]
    for response in (
        client.get("/local/cli-sessions", params=query),
        client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": picks}),
    ):
        assert response.status_code == 502
        assert response.json()["detail"] == "Grok Build could not give its sessions."


@pytest.mark.usefixtures("cursor")
@pytest.mark.parametrize("engine", [False, True])
@pytest.mark.parametrize(
    ("provider", "installed", "choice"),
    [
        ("acp:cursor", False, None),
        ("acp:cursor", False, provider_choices.ProviderChoice()),
        ("acp:cursor", True, provider_choices.ProviderChoice(enabled=False, removed=True)),
        ("acp:no-such-agent", True, None),
    ],
    ids=["never-added", "added-not-installed", "turned-off", "unknown"],
)
def test_a_session_list_never_installs_or_starts_an_agent_that_is_off(
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    installed: bool,
    choice: provider_choices.ProviderChoice | None,
    engine: bool,
) -> None:
    """The list and the import refuse the agent before its reader starts.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
        provider: The agent.
        installed: Whether Skynet installed its current version.
        choice: The owner's saved choice.
        engine: Whether the engine runs and has no account for the agent.
    """
    started: list[str] = []

    async def resolve(_self: object, agent_id: str) -> None:
        """Record an install or start, which must not happen.

        Args:
            _self: The catalog.
            agent_id: The agent.

        Raises:
            RegistryError: Always.
        """
        started.append(agent_id)
        raise acp_registry.RegistryError("install_failed", "no network in this test")

    monkeypatch.setattr(acp_registry.Catalog, "resolve", resolve)
    for name in ("installed", "installed_any_version"):
        monkeypatch.setattr(acp_registry.RegistryProviderFactory, name, lambda _self: installed)
    if choice is not None:
        provider_choices.save_choice(provider_choices.choices_path(settings.local_state_dir), provider, choice)
    if engine:
        _use_engine(monkeypatch, {"scan": T3UnsupportedError("unsupported", "no account"), "used": []})
    client, _ = _app()
    picks = [{"provider": provider, "account": FIRST, "id": "one"}]
    for response in (
        client.get("/local/cli-sessions", params={"path": str(folder), "provider": provider}),
        client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": picks}),
    ):
        assert response.status_code == 502
        assert response.json()["detail"].endswith("could not give its sessions.")
    assert started == []


def test_the_engines_chats_get_rows(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat that only the engine has gets a row, and an engine that is off gives 503.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    http, store = _app()
    at = "2026-01-04T00:00:00.000Z"
    chat: dict[str, object] = {
        "id": "22222222-2222-4222-8222-222222222222",
        "title": "New",
        "folder": str(folder),
        "pinned": False,
        "createdAt": at,
        "updatedAt": at,
    }

    async def call(*_call: str) -> list[dict[str, object]]:
        """Give the engine's chat list.

        Returns:
            The list.
        """
        return [chat]

    engine = SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    monkeypatch.setattr(local_session_import, "get_engine", lambda: engine)
    assert http.post("/local/cli-sessions/links").json() == {"added": 1}
    with store._session_factory() as db:
        [row] = db.query(AgentConversationModel).all()
        assert (row.id, row.username, row.title) == (chat["id"], "alice", "New")
    assert http.get(f"/local/cli-sessions/history/{chat['id']}").json() == {"resumed": None}

    def off() -> None:
        """Fail as an engine that does not run.

        Raises:
            T3DisconnectedError: Always.
        """
        raise T3DisconnectedError("disconnected", "off")

    engine.client = off
    assert http.post("/local/cli-sessions/links").status_code == 503


def _use_engine(monkeypatch: pytest.MonkeyPatch, answers: dict[str, object]) -> list[tuple[object, ...]]:
    """Run a fake engine that gives fixed answers of its import API.

    Args:
        monkeypatch: Pytest's patcher.
        answers: The answer of each method; an exception is raised.

    Returns:
        The calls, in their order.
    """
    calls: list[tuple[object, ...]] = []

    async def call(_group: str, method: str, *args: object) -> object:
        """Record a call and answer it.

        Args:
            _group: The API group.
            method: The method.
            *args: Its arguments.

        Returns:
            The fixed answer.
        """
        calls.append((method, *args))
        answer = answers[method]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(
        local_session_import, "get_engine", lambda: SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    )
    return calls


def _no_own_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a test that starts an ACP CLI outside the engine.

    Args:
        monkeypatch: Pytest's patcher.
    """

    async def refuse(*_args: object, **_options: object) -> list[CliSession]:
        """Fail.

        Args:
            *_args: Unused.
            **_options: Unused.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("Skynet started the CLI itself")

    monkeypatch.setattr(local_session_import, "list_acp_sessions", refuse)


def test_the_engine_lists_and_imports_acp_sessions(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine makes the chat of an ACP session, and Skynet stores no second chat for it.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    _no_own_reader(monkeypatch)
    entries = [
        {"id": "acp-cursor:old", "title": "Old", "updatedAt": "2026-01-01T00:00:00.000Z"},
        {"id": "acp-cursor:new", "title": "New", "updatedAt": "2026-01-02T00:00:00.000Z"},
    ]
    account = local_session_import.accounts.engine_account("acp:cursor")
    entries = [{**entry, "id": entry["id"].replace("acp-cursor", account)} for entry in entries]
    done = [{"sessionId": f"{account}:new", "chatId": "thread:provider:new", "error": None}]
    calls = _use_engine(monkeypatch, {"scan": entries, "import": done, "used": []})
    client, store = _app()

    query = {"path": str(folder), "provider": "acp:cursor"}
    listed = client.get("/local/cli-sessions", params=query).json()["sessions"]
    assert [(each["id"], each["title"], each["message_count"]) for each in listed] == [
        ("new", "New", 0),
        ("old", "Old", 0),
    ]

    picks = [{key: listed[0][key] for key in ("provider", "account", "id")}]
    answer = client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": picks})
    assert answer.json() == {"imported": ["thread:provider:new"]}
    assert ("scan", {"folder": str(folder), "account": account}) in calls
    assert calls[-1] == ("import", [f"{account}:new"])
    with store._session_factory() as db:
        assert db.query(AgentConversationModel).count() == 0


def test_only_a_listed_session_that_its_cli_can_delete_is_deleted(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The delete reaches the engine for one deletable session, and for no other.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    _no_own_reader(monkeypatch)
    account = local_session_import.accounts.engine_account("acp:cursor")
    at = "2026-01-01T00:00:00.000Z"
    entries = [
        {"id": f"{account}:old", "title": "Old", "updatedAt": at, "canDelete": True},
        {"id": f"{account}:kept", "title": "Kept", "updatedAt": at},
    ]
    answers: dict[str, object] = {"scan": entries, "delete": None}
    calls = _use_engine(monkeypatch, answers)
    client, _ = _app()

    query = {"path": str(folder), "provider": "acp:cursor"}
    listed = client.get("/local/cli-sessions", params=query).json()["sessions"]
    assert {each["id"]: each["can_delete"] for each in listed} == {"old": True, "kept": False}

    def delete(session_id: str, provider: str = "acp:cursor", path: Path = folder) -> int:
        """Ask for one delete.

        Args:
            session_id: The session.
            provider: Its CLI.
            path: The folder.

        Returns:
            The status of the answer.
        """
        session = {"provider": provider, "account": listed[0]["account"], "id": session_id}
        return client.post("/local/cli-sessions/delete", json={"path": str(path), "session": session}).status_code

    assert [delete("kept"), delete("gone"), delete("old", "claude")] == [404, 404, 404]
    assert delete("old", path=folder.parent) == 400
    assert not [call for call in calls if call[0] == "delete"]
    assert delete("old") == 200
    assert calls[-1] == ("delete", f"{account}:old")
    answers["delete"] = T3DisconnectedError("disconnected", "off")
    assert delete("old") == 502


def test_a_session_of_an_engine_chat_does_not_show_again(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A session that a chat of the engine uses is neither listed nor imported.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    _use_engine(monkeypatch, {"used": ["one"]})
    client, _ = _app()

    assert _listed(client, folder) == ["two"]
    assert _import(client, folder, "one") == []


@pytest.mark.usefixtures("cursor_on")
def test_skynet_reads_a_cli_that_the_engine_cannot_list(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An account without a session list in the engine keeps Skynet's own way.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    taken_by_call: list[set[tuple[str, str]]] = []

    async def own(
        provider: str, _root: Path, taken: set[tuple[str, str]], only: set[tuple[str, str, str]] | None = None
    ) -> list[CliSession]:
        """List one session as Skynet's own reader.

        Args:
            provider: The CLI.
            _root: The folder.
            taken: The sessions that chats use.
            only: The picked sessions.

        Returns:
            The session.
        """
        taken_by_call.append(taken)
        return [CliSession(provider, FIRST, "own", "own", "Own", None, _AT, 0, [])]

    monkeypatch.setattr(local_session_import, "list_acp_sessions", own)
    _use_engine(monkeypatch, {"scan": T3UnsupportedError("unsupported", "no list"), "used": ["theirs"]})
    client, _ = _app()

    listed = client.get("/local/cli-sessions", params={"path": str(folder), "provider": "acp:cursor"}).json()
    assert [each["id"] for each in listed["sessions"]] == ["own"]
    assert ("acp:cursor", "theirs") in taken_by_call[0]


def test_an_import_that_the_engine_refuses_is_an_error(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused session is no silent success, but it does not hide the chats that the same request made.

    Args:
        folder: The picked folder.
        monkeypatch: Pytest's patcher.
    """
    _no_own_reader(monkeypatch)
    account = local_session_import.accounts.engine_account("acp:cursor")
    entry = {"id": f"{account}:one", "title": "One", "updatedAt": ""}
    refused = [{"sessionId": entry["id"], "chatId": None, "error": "The CLI refused."}]
    _use_engine(monkeypatch, {"scan": [entry], "import": refused, "used": []})
    client, _ = _app()
    acp = {"provider": "acp:cursor", "account": FIRST, "id": "one"}
    file = {"provider": "claude-code", "account": FIRST, "id": "one"}

    alone = client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": [acp]})
    assert (alone.status_code, alone.json()["detail"]) == (502, "The CLI refused.")
    both = client.post("/local/cli-sessions/import", json={"path": str(folder), "sessions": [acp, file]})
    assert len(both.json()["imported"]) == 1


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_with_the_engine_in_wsl_only_the_engine_gives_sessions(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine gets the real Linux folder. Skynet reads no session file and starts no CLI on Windows itself."""
    _no_own_reader(monkeypatch)
    linux = tmp_path.resolve() / "linux"
    linux.mkdir()
    home = turn_on(monkeypatch, linux)
    for name in ("app", "other"):
        (home / name).mkdir()
    (home / "link").symlink_to(home / "app")
    picked = [str(folder), wsl_engine.windows_name(str(home / "app"))]
    (tmp_path / "state" / PICKED_FOLDERS_FILE).write_text(json.dumps(picked))
    account = local_session_import.accounts.engine_account("acp:cursor")
    entry = {"id": f"{account}:new", "title": "New", "updatedAt": "2026-01-02T00:00:00.000Z"}
    answers: dict[str, object] = {"scan": [entry]}
    answers["import"] = [{"sessionId": entry["id"], "chatId": "thread:new", "error": None}]
    calls = _use_engine(monkeypatch, answers)
    monkeypatch.setitem(local_session_import.registry.PROVIDERS, "acp:cursor", SimpleNamespace(label="Grok Build"))
    client, _store = _app()

    answer = client.get("/local/cli-sessions", params={"path": str(home / "app")}).json()
    assert answer == {"sessions": [], "whole_folder_only": True}
    query = {"path": str(home / "link"), "provider": "acp:cursor"}
    assert [each["id"] for each in client.get("/local/cli-sessions", params=query).json()["sessions"]] == ["new"]
    picks = [{"provider": "acp:cursor", "account": FIRST, "id": "new"}]
    body = {"path": str(home / "link"), "sessions": picks}
    assert client.post("/local/cli-sessions/import", json=body).json() == {"imported": ["thread:new"]}
    asked = {"folder": str(home / "app"), "account": account}
    assert calls == [("scan", asked), ("scan", asked), ("import", [entry["id"]])]

    answers["scan"] = T3UnsupportedError("unsupported", "No list.")
    assert client.get("/local/cli-sessions", params=query).status_code == 502
    assert client.post("/local/cli-sessions/import", json=body).status_code == 502
    for refused in (home / "other", folder):
        answer = client.get("/local/cli-sessions", params={"path": str(refused)})
        assert (answer.status_code, answer.json()["code"]) == (400, "local.folder_not_picked")
