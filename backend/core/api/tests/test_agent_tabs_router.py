"""Tests for the generalist's tab and optimization tools (SKY-1149).

A mini app mounts the router with stand-ins for the chat, dataset, artifact,
run and setup draft stores, so each route runs in process with no database.
The pure tests cover the clone mapping and the launch check. The last tests
run the real setup draft write on an in-memory SQLite database.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...storage.artifacts import ArtifactNotFoundError
from ...storage.models import AgentConversationModel, Base, SetupDraftModel
from ...storage.usage import compute_user_storage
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
    lock_setup_draft_row,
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
    "proposer": {"retired_setting": "codex", "ralph": False, "max_tool_calls": 9},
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
        """Return a stored run, or 404 like the real access check; Postgres refuses a NUL."""
        if "\x00" in optimization_id:
            raise ValueError("A string literal cannot contain NUL (0x00) characters.")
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
    monkeypatch.setattr(
        agent_tabs, "dataset_owner", lambda _s, dataset_id: "alice" if dataset_id in data.datasets else None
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
    for kind in ("tasks", "optimizations", "changes", "library"):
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
        "kinds": ["setup", "data", "tasks", "optimizations", "changes", "library", "artifact"],
    }
    assert _open(client, kind="data", ref="ds-other") == {"status": "error", "code": "dataset_not_found"}
    assert _open(client, kind="artifact", ref="art-other") == {"status": "error", "code": "artifact_not_found"}
    assert _open(client, kind="artifact", ref="bad\x00id") == {"status": "error", "code": "artifact_not_found"}


@pytest.mark.parametrize("kind", ["setup", "tasks", "optimizations", "changes", "library"])
def test_open_tab_refuses_a_ref_on_a_kind_that_takes_none(client: TestClient, kind: str) -> None:
    """A kind with no ref cannot carry an id the tool never checked, such as another user's run.

    Args:
        client: The router's test client.
        kind: A tab kind that takes no ref.
    """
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
    queued = {"status": "queued", "tab": {"kind": "setup", "ref": None, "preview": True}}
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


def test_start_clone_over_a_setup_in_progress_needs_replace(client: TestClient, stores: _Stores) -> None:
    """A clone refuses to overwrite the user's edits; with replace it writes the run's settings."""
    stores.runs["run-1"] = {"payload": _STORED_RUN, "payload_overview": {"name": "Shown name"}}
    state = initial_wizard_state()
    state["meta"]["name"] = "Edited"
    stores.drafts[_CHAT] = setup_draft_payload("alice", state, None)
    clone = {"conversation_id": _CHAT, "clone_from": "run-1"}
    assert client.post("/agent/optimization/start", json=clone).json() == {
        "status": "error",
        "code": "setup_in_progress",
    }
    kept = draft_wizard_state(stores.drafts[_CHAT])
    assert kept is not None
    assert kept["meta"]["name"] == "Edited"

    response = client.post("/agent/optimization/start", json={**clone, "replace": True})
    assert response.json()["status"] == "queued"
    replaced = draft_wizard_state(stores.drafts[_CHAT])
    assert replaced is not None
    assert replaced["meta"]["name"] == "Shown name"


def test_the_empty_setup_starts_private_as_in_the_web_app() -> None:
    """The base of the shared contract cases is the web's start state plus a goal, a source, models and a metric."""
    contract = Path(__file__).parents[4] / "contracts" / "run-setup" / "cases.json"
    web = json.loads(contract.read_text(encoding="utf-8"))["base"]
    state = initial_wizard_state()
    assert state["meta"] == web["meta"]
    assert state["meta"]["isPrivate"] is True
    assert state["inputs"] == web["inputs"]


@pytest.mark.parametrize("private", [True, False])
def test_start_clone_over_an_older_blank_setup_needs_no_replace(
    client: TestClient, stores: _Stores, private: bool
) -> None:
    """Older servers wrote the blank setup as not private. It holds no user work either."""
    stores.runs["run-1"] = {"payload": _STORED_RUN, "payload_overview": {"name": "Shown name"}}
    state = initial_wizard_state()
    state["meta"]["isPrivate"] = private
    stores.drafts[_CHAT] = setup_draft_payload("alice", state, None)
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT, "clone_from": "run-1"})
    assert response.json()["status"] == "queued"


def test_start_clone_over_the_blank_setup_needs_no_replace(client: TestClient, stores: _Stores) -> None:
    """The blank setup that a plain start wrote holds no user work, so a clone writes over it."""
    stores.runs["run-1"] = {"payload": _STORED_RUN, "payload_overview": {"name": "Shown name"}}
    assert client.post("/agent/optimization/start", json={"conversation_id": _CHAT}).json()["status"] == "queued"
    assert draft_wizard_state(stores.drafts[_CHAT]) == initial_wizard_state()
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT, "clone_from": "run-1"})
    assert response.json()["status"] == "queued"
    state = draft_wizard_state(stores.drafts[_CHAT])
    assert state is not None
    assert state["meta"]["name"] == "Shown name"
    assert state["task"]["repo"]["repository"] == "acme/bot"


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


def test_start_refuses_a_clone_id_with_a_nul(client: TestClient, stores: _Stores) -> None:
    """A NUL in the run id is an unknown run, not a database error."""
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT, "clone_from": "bad\x00id"})
    assert response.status_code == 200
    assert response.json() == {"status": "error", "code": "clone_not_found"}
    assert stores.drafts == {}


@pytest.mark.parametrize(
    ("domain_code", "status", "code"),
    [("user.storage.quota_exceeded", 409, "storage_full"), ("wizard.setup_draft.too_large", 413, "setup_too_large")],
)
def test_start_answers_a_write_refusal_as_a_result(
    client: TestClient, stores: _Stores, monkeypatch: pytest.MonkeyPatch, domain_code: str, status: int, code: str
) -> None:
    """A full storage budget or a setup too large to store is a refusal the agent reads, not an HTTP error.

    Args:
        client: The router's test client.
        stores: The fake stores behind the router.
        monkeypatch: Replaces the draft writer.
        domain_code: The error the writer raises.
        status: The HTTP status of that error.
        code: The refusal code the agent gets.
    """

    def refused(*_args: Any, **_kwargs: Any) -> int:
        """Fail as the real writer does."""
        raise DomainError(domain_code, status=status)

    monkeypatch.setattr(agent_tabs.setup_draft, "save_chat_setup_draft", refused)
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT})
    assert response.status_code == 200
    assert response.json() == {"status": "error", "code": code}
    assert stores.drafts == {}


def test_launch_names_the_missing_fields_then_queues(client: TestClient, stores: _Stores) -> None:
    """Launch needs a complete draft; it only queues the Setup tab's launch."""
    launch = {"conversation_id": _CHAT}
    assert client.post("/agent/optimization/launch", json=launch).json() == {"status": "error", "code": "no_setup"}
    client.post("/agent/optimization/start", json=launch)
    assert client.post("/agent/optimization/launch", json=launch).json() == {
        "status": "error",
        "code": "setup_incomplete",
        "missing": ["task_objective", "repository", "reflection_model_config", "metric_code"],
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
    # A key the proposer model does not define is dropped with the knobs no run reads.
    assert optimizer["proposer"] == {"ralph": False}
    # The metric model equals the reflection model's name, so the code's use of it decides.
    assert slices["workspace"]["metricCode"] == "def metric(): return 1"
    assert slices["workspace"]["metricModel"] is None
    assert slices["workspace"]["metricTimeoutSeconds"] == 30
    assert slices["meta"] == {"name": "Payload name", "description": "Sort refund tickets", "isPrivate": True}
    assert slices["limit"] == 500


def _metric_slice(code: str, metric_model: dict[str, Any]) -> Any:
    """Clone a run whose metric has the given code and stored model.

    Args:
        code: The metric code.
        metric_model: The scorer's stored model.

    Returns:
        The clone's metric model.
    """
    run = {**_STORED_RUN, "scorer": {"metric_code": code, "model": metric_model}}
    return clone_slices(run, None)["workspace"]["metricModel"]


def test_clone_keeps_the_metric_model_the_code_names_or_cannot_be_read() -> None:
    """As the wizard's clone: an exact ``model=`` name, a name in a variable or unparsable code keeps it."""
    judge = {"name": "anthropic/claude-judge"}
    assert _metric_slice('llm(model="anthropic/claude-judge")', judge) == judge
    assert _metric_slice('MODEL = "anthropic/claude-judge"\nllm(model=MODEL)', judge) == judge
    assert _metric_slice("def metric(:\n    return 1", judge) == judge


def test_clone_keeps_the_metric_model_of_code_too_deep_to_parse() -> None:
    """Code that overflows the parser cannot be read, so the clone keeps the stored model, not a 500."""
    judge = {"name": "anthropic/claude-judge"}
    assert _metric_slice("x = 1" + "+1" * 100_000, judge) == judge
    assert _metric_slice("x = " + "-" * 1_000_000 + "1", judge) == judge


def test_clone_drops_a_metric_model_named_only_in_a_comment() -> None:
    """A name in a comment is not a ``model=`` declaration, so the metric uses the reflection model."""
    judge = {"name": "anthropic/claude-judge"}
    assert _metric_slice("# was anthropic/claude-judge\nllm()", judge) is None
    assert _metric_slice('llm(model="openai/other")', judge) is None


def test_clone_drops_a_metric_model_equal_to_a_run_model() -> None:
    """A metric model that equals the task, reflection or extra model adds nothing."""
    task = _STORED_RUN["task_model_config"]
    assert _metric_slice(f'llm(model="{task["name"]}")', dict(task)) is None
    extra = {"name": "google/gemini-extra"}
    run = {
        **_STORED_RUN,
        "extra_reflection_model_configs": [extra],
        "scorer": {"metric_code": 'llm(model="google/gemini-extra")', "model": dict(extra)},
    }
    assert clone_slices(run, None)["workspace"]["metricModel"] is None


def test_cloned_state_stops_following_defaults_and_keeps_the_limit() -> None:
    """A clone writes its own models and limit, as the wizard's clone does."""
    state = cloned_wizard_state(_STORED_RUN, "Run")
    assert state["optimizer"]["followsDefaults"] == {"taskModel": False, "reflectionModel": False}
    assert state["optimizer"]["budgetUncapped"] is False
    assert state["optimizer"]["budgetUncappedForced"] is False
    assert state["step"] == "task"
    assert state["inputs"]["mode"] == "single"


def test_missing_launch_fields_checks_local_folder_and_pairs_dataset() -> None:
    """A local folder replaces the repository, and a pairs run that needs data needs a dataset."""
    state = cloned_wizard_state(_STORED_RUN, "Run")
    state["task"]["needsData"] = True
    state["task"]["repo"] = {"localPath": ""}
    state["inputs"]["mode"] = "pairs"
    assert missing_launch_fields(state) == ["repo_path", "dataset"]
    state["task"]["repo"] = {"localPath": "/work/bot"}
    state["inputs"]["sourceDatasetId"] = "ds-1"
    assert missing_launch_fields(state) == []


@pytest.mark.parametrize("needs_data", [None, False])
def test_missing_launch_fields_ignores_inputs_the_task_does_not_need(needs_data: bool | None) -> None:
    """The start slider ignores the inputs of a task that needs no data, so the launch does too (SKY-1367).

    Args:
        needs_data: The task's ``needsData``; ``None`` leaves it out.
    """
    state = cloned_wizard_state(_STORED_RUN, "Run")
    state["task"].pop("needsData", None)
    if needs_data is not None:
        state["task"]["needsData"] = needs_data
    state["inputs"] = {"mode": "pairs", "cases": []}
    assert missing_launch_fields(state) == []


def test_missing_launch_fields_needs_no_name() -> None:
    """The start slider starts a setup with no name, so the launch does too (SKY-1367)."""
    state = cloned_wizard_state(_STORED_RUN, "Run")
    state["meta"]["name"] = " "
    assert missing_launch_fields(state) == []


_CONTRACT = 'version = 1\n[paths]\neditable = ["src"]\n[run]\nentry = "src/run.py:main"\n'


@pytest.mark.parametrize(
    ("contract", "missing"),
    [
        (_CONTRACT + '[metric]\nfiles = ["eval"]\nentry = ["python", "eval/score.py"]\n', []),
        (_CONTRACT + '[metric]\nentry = "eval/score.py:grade"\n', ["metric_code"]),
        ("", ["metric_code"]),
        ("[metric\n", ["metric_code"]),
        ("\ud800", ["metric_code"]),
    ],
)
def test_missing_launch_fields_accepts_a_metric_command(contract: str, missing: list[str]) -> None:
    """A valid ``ascent.toml`` whose metric entry is a command needs no ``metric.py`` (SKY-1367).

    Args:
        contract: The draft's ``ascent.toml`` text.
        missing: The fields the launch still lacks.
    """
    state = cloned_wizard_state(_STORED_RUN, "Run")
    state["workspace"]["metricCode"] = ""
    state["workspace"]["files"] = {"ascent.toml": contract}
    assert missing_launch_fields(state) == missing


def test_missing_launch_fields_reads_the_repositorys_contract_behind_the_drafts() -> None:
    """A metric command of the repository's own file counts until the draft replaces the file."""
    state = cloned_wizard_state(_STORED_RUN, "Run")
    state["workspace"]["metricCode"] = ""
    command = _CONTRACT + '[metric]\nfiles = ["eval"]\nentry = ["python", "eval/score.py"]\n'
    assert missing_launch_fields(state, command) == []
    state["workspace"]["files"] = {"ascent.toml": " "}
    assert missing_launch_fields(state, command) == []
    state["workspace"]["files"] = {"ascent.toml": _CONTRACT}
    assert missing_launch_fields(state, command) == ["metric_code"]


def test_draft_wizard_state_reads_only_a_valid_session_value() -> None:
    """A missing or broken session value holds no setup."""
    assert draft_wizard_state(None) is None
    assert draft_wizard_state({"values": {WIZARD_SESSION_KEY: "not json"}}) is None
    assert draft_wizard_state({"values": {WIZARD_SESSION_KEY: "[1]"}}) is None
    assert draft_wizard_state(setup_draft_payload("Alice", {"step": "task"}, None)) == {"step": "task"}


def _enable_foreign_keys(dbapi_connection: Any, _record: object) -> None:
    """Turn on SQLite FK checks, so the draft row needs its chat as on Postgres.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record, unused.
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")


def _sqlite_store(quota_bytes: int = 10**12) -> SimpleNamespace:
    """Build a job store on an in-memory database with alice's chat, bob's chat and one stored run.

    Args:
        quota_bytes: The owner's storage budget.

    Returns:
        The store: its ``engine``, ``get_job`` and the storage budget reads.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", _enable_foreign_keys)
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    with Session(engine) as session:
        for chat_id, owner in ((_CHAT, "alice"), ("chat-bob", "bob")):
            session.add(AgentConversationModel(id=chat_id, username=owner, title="", created_at=now, updated_at=now))
        session.commit()
    runs = {"run-1": {"username": "alice", "payload": _STORED_RUN, "payload_overview": {"name": "Shown name"}}}
    return SimpleNamespace(
        engine=engine,
        get_job=lambda optimization_id: runs[optimization_id],
        get_effective_user_storage_quota=lambda _username: quota_bytes,
        compute_user_storage=lambda username: compute_user_storage(engine, username),
    )


def _sqlite_client(store: SimpleNamespace) -> TestClient:
    """Mount the router on the store with auth bypassed.

    Args:
        store: The SQLite-backed job store.

    Returns:
        A test client for the router.
    """
    app = FastAPI()
    app.include_router(create_agent_tabs_router(job_store=store))
    bypass_auth(app)
    return TestClient(app)


def _stored_row(engine: Engine) -> SetupDraftModel | None:
    """Read alice's draft row for the test chat.

    Args:
        engine: The test engine.

    Returns:
        The row, or ``None`` when there is none.
    """
    with Session(engine) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        if row is not None:
            session.expunge(row)
        return row


def test_lock_takes_the_chat_lock_before_the_draft_row() -> None:
    """The chat lock comes first, as in the chat delete, and a chat with no draft gets a row to lock."""
    store = _sqlite_store()
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        """Keep each SQL statement in order."""
        statements.append(" ".join(statement.split()))

    event.listen(store.engine, "before_cursor_execute", record)
    with Session(store.engine) as session:
        lock_setup_draft_row(session, "alice", _CHAT)
        session.commit()
    touched = [
        "chat"
        if "FROM agent_conversations" in sql
        else "insert"
        if sql.startswith("INSERT INTO setup_drafts")
        else "row"
        for sql in statements
        if "agent_conversations" in sql or "setup_drafts" in sql
    ]
    assert touched == ["chat", "insert", "row"]
    row = _stored_row(store.engine)
    assert row is not None
    assert row.deleted is True
    assert row.revision == 0


@pytest.mark.parametrize("chat", ["chat-gone", "chat-bob"])
def test_lock_refuses_a_chat_that_is_gone_or_not_the_callers(chat: str) -> None:
    """A deleted chat or another account's chat gets no draft row.

    Args:
        chat: A chat that is deleted or that another account owns.
    """
    store = _sqlite_store()
    with Session(store.engine) as session, pytest.raises(DomainError) as raised:
        lock_setup_draft_row(session, "alice", chat)
    assert raised.value.code == "agent.conversation.not_found"


def test_start_clone_and_launch_write_the_real_draft() -> None:
    """Start writes revision 1, a clone writes revision 2 and keeps the chat, and launch reads it."""
    store = _sqlite_store()
    client = _sqlite_client(store)
    start = {"conversation_id": _CHAT}
    assert client.post("/agent/optimization/start", json=start).json()["status"] == "queued"
    row = _stored_row(store.engine)
    assert row is not None
    assert (row.revision, row.deleted, row.chat) == (1, False, None)
    assert draft_wizard_state({"values": row.draft_values}) == initial_wizard_state()
    assert client.post("/agent/optimization/launch", json=start).json()["code"] == "setup_incomplete"

    with Session(store.engine) as session:
        stored = session.get(SetupDraftModel, ("alice", _CHAT))
        assert stored is not None
        stored.chat = {"id": "setup-1", "kicked": ["task"], "messages": []}
        session.commit()
    cloned = client.post("/agent/optimization/start", json={**start, "clone_from": "run-1"})
    assert cloned.json()["tab"]["kind"] == "setup"
    row = _stored_row(store.engine)
    assert row is not None
    assert row.revision == 2
    assert row.chat == {"id": "setup-1", "kicked": ["task"], "messages": []}
    state = draft_wizard_state({"values": row.draft_values})
    assert state is not None
    assert state["meta"]["name"] == "Shown name"
    assert "fake-key" not in json.dumps(row.draft_values)

    # A start with no clone keeps the setup in progress.
    client.post("/agent/optimization/start", json=start)
    row = _stored_row(store.engine)
    assert row is not None
    assert row.revision == 2
    assert client.post("/agent/optimization/launch", json=start).json() == {"status": "queued", "action": "launch"}


def test_start_on_a_full_storage_budget_stores_nothing() -> None:
    """The real quota check refuses the write, and the chat keeps no draft."""
    store = _sqlite_store(quota_bytes=0)
    client = _sqlite_client(store)
    response = client.post("/agent/optimization/start", json={"conversation_id": _CHAT})
    assert response.status_code == 200
    assert response.json() == {"status": "error", "code": "storage_full"}
    # The shared SQLite connection of the usage read can keep the lock's empty
    # row; that row reads as no draft, as on Postgres where it rolls back.
    row = _stored_row(store.engine)
    assert row is None or (row.deleted, row.revision) == (True, 0)


def test_open_tab_refuses_an_admin_a_dataset_that_does_not_exist() -> None:
    """An admin may read every dataset, but a missing one still gets no tab."""
    client = _sqlite_client(_sqlite_store())
    response = client.post("/agent/tabs/open", json={"conversation_id": _CHAT, "kind": "data", "ref": "ds-missing"})
    assert response.json() == {"status": "error", "code": "dataset_not_found"}
