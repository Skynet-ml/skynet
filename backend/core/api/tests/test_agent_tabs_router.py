"""Tests for the generalist's tab and optimization tools (SKY-1149).

A mini app mounts the router with stand-ins for the chat, dataset, artifact,
run and setup draft stores, so each route runs in process with no database.
The pure tests cover the clone mapping and the launch check.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...storage.artifacts import ArtifactNotFoundError
from ..errors import DomainError
from ..routers import agent_tabs
from ..routers.agent_tabs import (
    WIZARD_SCREEN_KEY,
    WIZARD_SESSION_KEY,
    clone_slices,
    cloned_wizard_state,
    create_agent_tabs_router,
    draft_wizard_state,
    initial_wizard_state,
    missing_launch_fields,
    setup_draft_payload,
)
from .conftest import bypass_auth

_CHAT = "chat-1"

_STORED_RUN: dict[str, Any] = {
    "name": "Payload name",
    "description": "Sort refund tickets",
    "is_private": True,
    "objective": "Classify tickets",
    "background": "Support inbox",
    "target": {
        "kind": "repo",
        "repo": {"repository": "acme/bot", "branch": "main", "commit": "abc123", "editable_paths": ["src"]},
        "setup_command": "pip install -e .",
    },
    "reflection_model_config": {"name": "openai/gpt-4o", "extra": {"api_key": "fake-key", "economy_mode": True}},
    "task_model_config": {"name": "openai/gpt-4o-mini"},
    "scorer": {"metric_code": "def metric(): return 1", "model": {"name": "openai/gpt-4o"}, "timeout_seconds": 30},
    "strategy": {"mode": "single", "engine": "gepa"},
    "max_cost_cents": 500,
    "proposer": {"host_cli": "codex", "host_cli_auto": True, "ralph": False, "max_tool_calls": 9},
}


class _Stores:
    """The stand-in stores one test reads and writes."""

    def __init__(self) -> None:
        """Start with one owned chat, no draft, no dataset, no artifact, no run and no row lock."""
        self.chats = {_CHAT}
        self.drafts: dict[str, dict[str, Any]] = {}
        self.datasets: set[str] = set()
        self.artifacts: set[str] = set()
        self.runs: dict[str, dict[str, Any]] = {}
        self.locks: list[str] = []


class _FakeArtifacts:
    """Answer ``get`` for the artifacts in the caller's workspace."""

    def __init__(self, stores: _Stores) -> None:
        """Keep the stores.

        Args:
            stores: The test's stores.
        """
        self.stores = stores

    def get(self, _username: str, artifact_id: str) -> dict[str, Any]:
        """Return the artifact, or raise when it is not in the workspace.

        Args:
            _username: The caller.
            artifact_id: The artifact.

        Returns:
            A stand-in artifact.
        """
        if artifact_id not in self.stores.artifacts:
            raise ArtifactNotFoundError(artifact_id)
        return {"id": artifact_id}


@pytest.fixture
def stores(monkeypatch: pytest.MonkeyPatch) -> _Stores:
    """Patch the router's stores with in-memory stand-ins.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The stores the stand-ins read and write.
    """
    data = _Stores()

    def load_job(_store: Any, optimization_id: str, _user: Any) -> dict[str, Any]:
        """Return a stored run, or 404 like the real access check."""
        if optimization_id not in data.runs:
            raise DomainError("optimization.not_found", status=404)
        return data.runs[optimization_id]

    def save_draft(
        _session: Any, _username: str, conversation_id: str, draft: dict[str, Any], *, job_store: Any
    ) -> int:
        """Keep the draft; ``job_store`` is required, as in the real writer."""
        assert job_store is not None
        data.drafts[conversation_id] = draft
        return 1

    monkeypatch.setattr(agent_tabs, "owns_chat", lambda _engine, _user, chat: chat in data.chats)
    monkeypatch.setattr(
        agent_tabs,
        "resolve_effective_role",
        lambda _s, dataset_id, _u: "owner" if dataset_id in data.datasets else None,
    )
    monkeypatch.setattr(agent_tabs, "ArtifactStore", lambda _engine: _FakeArtifacts(data))
    monkeypatch.setattr(agent_tabs, "load_job_for_user", load_job)
    monkeypatch.setattr(agent_tabs, "lock_setup_draft_row", lambda _session, _username, chat: data.locks.append(chat))
    monkeypatch.setattr(agent_tabs.setup_draft, "save_chat_setup_draft", save_draft)
    monkeypatch.setattr(
        agent_tabs.setup_draft,
        "load_chat_setup_draft",
        lambda _session, _username, conversation_id: data.drafts.get(conversation_id),
    )
    return data


@pytest.fixture
def client(stores: _Stores) -> TestClient:
    """Mount the router on a mini app with auth bypassed.

    Args:
        stores: The patched stores; the router reads them at build time.

    Returns:
        A test client for the router.
    """
    app = FastAPI()
    app.include_router(create_agent_tabs_router(job_store=SimpleNamespace(engine=None)))
    bypass_auth(app)
    return TestClient(app)


def _open(client: TestClient, **body: Any) -> dict[str, Any]:
    """Call ``open_tab`` in the test chat.

    Args:
        client: The test client.
        **body: The tab fields.

    Returns:
        The tool result.
    """
    response = client.post("/agent/tabs/open", json={"conversation_id": _CHAT, **body})
    assert response.status_code == 200
    return response.json()


def test_open_tab_queues_each_kind(client: TestClient, stores: _Stores) -> None:
    """Every known kind queues its tab; a blank ref becomes null."""
    stores.datasets.add("ds-1")
    stores.artifacts.add("art-1")
    assert _open(client, kind="setup") == {
        "status": "queued",
        "tab": {"kind": "setup", "ref": None, "preview": False},
    }
    for kind in ("tasks", "changes", "library"):
        assert _open(client, kind=kind, ref="  ")["tab"] == {"kind": kind, "ref": None, "preview": False}
    assert _open(client, kind="data", ref="ds-1", preview=True)["tab"] == {
        "kind": "data",
        "ref": "ds-1",
        "preview": True,
    }
    assert _open(client, kind="artifact", ref="art-1")["tab"]["ref"] == "art-1"


def test_open_tab_refuses_unknown_kind_unread_data_and_foreign_artifact(client: TestClient) -> None:
    """The chat opens no tab the user cannot read."""
    assert _open(client, kind="settings") == {
        "status": "error",
        "code": "unknown_tab_kind",
        "kinds": ["setup", "data", "tasks", "changes", "library", "artifact"],
    }
    assert _open(client, kind="data", ref="ds-other") == {"status": "error", "code": "dataset_not_found"}
    assert _open(client, kind="artifact", ref="art-other") == {"status": "error", "code": "artifact_not_found"}
    assert _open(client, kind="artifact", ref="bad\x00id") == {"status": "error", "code": "artifact_not_found"}


@pytest.mark.parametrize("kind", ["setup", "tasks", "changes", "library"])
def test_open_tab_refuses_a_ref_on_a_kind_that_takes_none(client: TestClient, kind: str) -> None:
    """A kind with no ref cannot carry an id the tool never checked, such as another user's run."""
    assert _open(client, kind=kind, ref="run-of-bob") == {"status": "error", "code": "unexpected_ref"}


def test_every_tool_refuses_a_chat_the_user_does_not_own(client: TestClient) -> None:
    """Another user's chat gets no tab, no draft and no launch."""
    for path, body in (
        ("/agent/tabs/open", {"kind": "setup"}),
        ("/agent/optimization/start", {}),
        ("/agent/optimization/launch", {}),
    ):
        response = client.post(path, json={"conversation_id": "chat-other", **body})
        assert response.json() == {"status": "error", "code": "chat_not_found"}


def test_start_writes_an_empty_setup_and_keeps_one_in_progress(client: TestClient, stores: _Stores) -> None:
    """The first start writes the empty setup; a second start keeps the user's edits. Each locks the row."""
    queued = {"status": "queued", "tab": {"kind": "setup", "ref": None, "preview": False}}
    assert client.post("/agent/optimization/start", json={"conversation_id": _CHAT}).json() == queued
    draft = stores.drafts[_CHAT]
    assert draft["values"][WIZARD_SCREEN_KEY] == "task"
    assert json.loads(draft["values"][WIZARD_SESSION_KEY]) == {"account": "alice", "state": initial_wizard_state()}
    state = draft_wizard_state(draft)
    assert state is not None
    state["meta"]["name"] = "Edited"
    stores.drafts[_CHAT] = setup_draft_payload("alice", state, {"chat": {"open": True}})
    assert client.post("/agent/optimization/start", json={"conversation_id": _CHAT}).json() == queued
    kept = draft_wizard_state(stores.drafts[_CHAT])
    assert kept is not None
    assert kept["meta"]["name"] == "Edited"
    assert stores.locks == [_CHAT, _CHAT]


def test_start_with_clone_from_fills_the_setup_from_the_run(client: TestClient, stores: _Stores) -> None:
    """A clone takes the run's settings, keeps the draft's chat and scrubs its keys."""
    stores.runs["run-1"] = {"payload": _STORED_RUN, "payload_overview": {"name": "Shown name"}}
    stores.drafts[_CHAT] = {"values": {}, "chat": {"open": True}}
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT, "clone_from": "run-1"})
    assert response.json()["tab"]["kind"] == "setup"
    draft = stores.drafts[_CHAT]
    assert draft["chat"] == {"open": True}
    assert "fake-key" not in json.dumps(draft)
    state = draft_wizard_state(draft)
    assert state is not None
    assert state["meta"]["name"] == "Shown name"
    assert state["task"]["repo"]["repository"] == "acme/bot"
    assert missing_launch_fields(state) == []


def test_start_refuses_a_chat_deleted_before_the_write(
    client: TestClient, stores: _Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat deleted after the ownership check is a refusal, not a 404."""

    def deleted(*_args: Any, **_kwargs: Any) -> int:
        """Fail as the real writer does when the chat row is gone."""
        raise DomainError("agent.conversation.not_found", status=404)

    monkeypatch.setattr(agent_tabs.setup_draft, "save_chat_setup_draft", deleted)
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT})
    assert response.status_code == 200
    assert response.json() == {"status": "error", "code": "chat_not_found"}
    assert stores.drafts == {}


def test_start_refuses_a_run_the_user_cannot_read(client: TestClient, stores: _Stores) -> None:
    """An unknown run writes no draft."""
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT, "clone_from": "run-x"})
    assert response.json() == {"status": "error", "code": "clone_not_found"}
    assert stores.drafts == {}


def test_launch_names_the_missing_fields_then_queues(client: TestClient, stores: _Stores) -> None:
    """Launch needs a complete draft; it only queues the Setup tab's launch."""
    launch = {"conversation_id": _CHAT}
    assert client.post("/agent/optimization/launch", json=launch).json() == {"status": "error", "code": "no_setup"}
    client.post("/agent/optimization/start", json=launch)
    assert client.post("/agent/optimization/launch", json=launch).json() == {
        "status": "error",
        "code": "setup_incomplete",
        "missing": ["job_name", "task_objective", "repository", "reflection_model_config", "metric_code"],
    }
    stores.drafts[_CHAT] = setup_draft_payload("alice", cloned_wizard_state(_STORED_RUN, "Run"), None)
    assert client.post("/agent/optimization/launch", json=launch).json() == {"status": "queued", "action": "launch"}


def test_clone_slices_maps_a_stored_run() -> None:
    """The mapping matches the wizard's ``cloneToSlices`` for the main fields."""
    slices = clone_slices(_STORED_RUN, None)
    assert slices["task"] == {
        "objective": "Classify tickets",
        "background": "Support inbox",
        "repo": {
            "repository": "acme/bot",
            "branch": "main",
            "commit": "abc123",
            "editablePaths": ["src"],
            "setupCommand": "pip install -e .",
        },
    }
    optimizer = slices["optimizer"]
    assert optimizer["reflectionModel"] == {
        "name": "openai/gpt-4o",
        "extra": {"api_key": "fake-key"},
        "economy_mode": True,
    }
    assert optimizer["choice"] == "gepa"
    assert optimizer["maxCostCents"] == 500
    # A host CLI the server picked is dropped with the knobs no run reads.
    assert optimizer["proposer"] == {"ralph": False}
    # The metric model equals the reflection model's name, so the code's use of it decides.
    assert slices["workspace"]["metricCode"] == "def metric(): return 1"
    assert slices["workspace"]["metricModel"] is None
    assert slices["workspace"]["metricTimeoutSeconds"] == 30
    assert slices["meta"] == {"name": "Payload name", "description": "Sort refund tickets", "isPrivate": True}
    assert slices["limit"] == 500


def test_cloned_state_stops_following_defaults_and_keeps_the_limit() -> None:
    """A clone writes its own models and limit, as the wizard's clone does."""
    state = cloned_wizard_state(_STORED_RUN, "Run")
    assert state["optimizer"]["followsDefaults"] == {"taskModel": False, "reflectionModel": False}
    assert state["optimizer"]["budgetUncapped"] is False
    assert state["optimizer"]["budgetUncappedForced"] is False
    assert state["step"] == "task"
    assert state["inputs"]["mode"] == "single"


def test_missing_launch_fields_checks_local_folder_and_pairs_dataset() -> None:
    """A local folder replaces the repository, and a pairs run needs a dataset."""
    state = cloned_wizard_state(_STORED_RUN, "Run")
    state["task"]["repo"] = {"localPath": ""}
    state["inputs"]["mode"] = "pairs"
    assert missing_launch_fields(state) == ["repo_path", "dataset"]
    state["task"]["repo"] = {"localPath": "/work/bot"}
    state["inputs"]["sourceDatasetId"] = "ds-1"
    assert missing_launch_fields(state) == []


def test_draft_wizard_state_reads_only_a_valid_session_value() -> None:
    """A missing or broken session value holds no setup."""
    assert draft_wizard_state(None) is None
    assert draft_wizard_state({"values": {WIZARD_SESSION_KEY: "not json"}}) is None
    assert draft_wizard_state({"values": {WIZARD_SESSION_KEY: "[1]"}}) is None
    assert draft_wizard_state(setup_draft_payload("Alice", {"step": "task"}, None)) == {"step": "task"}
