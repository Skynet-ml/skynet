"""Tests for the UI library, UI share and setup stage routes (SKY-1057).

The routes run on in-memory SQLite with foreign keys on, as in Postgres. The
tests cover the rollout switch, save and update, open on a dataset, the
typed results for a full library and for columns that do not fit, rename and
delete, the share by email with the same answer for an unknown email, the
rate limit, stop, accept, decline, the update notice, the setup stage and
the 404 for another account's rows.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...storage.artifacts import MAX_SHARES_PER_HOUR, ArtifactRecord, ArtifactStore
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.models import AgentConversationModel, ArtifactModel, Base, UserModel
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.artifact_jobs import create_artifact_jobs_router
from ..routers.artifact_library import create_artifact_library_router, setup_report
from ..routers.artifacts import create_artifacts_router

_ALICE = AuthenticatedUser(username="alice@example.test", role="user", groups=())
_BOB = AuthenticatedUser(username="bob@example.test", role="user", groups=())
_UI = """<script>
const rows = await window.skynet.data.read({limit: 50});
await window.skynet.data.writeColumns({rows: [{id: 0, values: {"label": "yes"}}]});
await window.skynet.connectors.call({connector: "github", method: "issues"});
fetch("https://example.test/x");
</script><p>"text"</p>"""


def _foreign_keys_on(dbapi_connection: object, _record: object) -> None:
    """Turn on SQLite foreign keys, as in Postgres.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record (unused).
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")  # type: ignore[attr-defined]


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        event.listen(self._engine, "connect", _foreign_keys_on)
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


class _Harness:
    """One app on one store, with a switch for the signed-in user."""

    def __init__(self) -> None:
        """Mount the artifact, job and library routers; seed two accounts, their chats and datasets."""
        self.store = _MemStore()
        self.user = _ALICE
        self.app = FastAPI()
        self.app.include_router(create_artifacts_router(job_store=self.store))
        self.app.include_router(create_artifact_jobs_router(job_store=self.store))
        self.app.include_router(create_artifact_library_router(job_store=self.store))
        self.app.dependency_overrides[get_authenticated_user] = lambda: self.user

        @self.app.exception_handler(DomainError)
        async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
            """Mirror the app-level envelope so tests can assert on ``code``."""
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "code": exc.code, "params": exc.params},
            )

        @self.app.exception_handler(RequestValidationError)
        async def _validation_error_handler(_request, _exc: RequestValidationError) -> JSONResponse:
            """Mirror the app-level 422, which does not echo the input back."""
            return JSONResponse(status_code=422, content={"code": "invalid_request"})

        self.client = TestClient(self.app)
        with Session(self.store.engine) as session:
            session.add(UserModel(email=_ALICE.username, name="a", password_hash="x"))
            session.add(UserModel(email=_BOB.username, name="b", password_hash="x"))
            session.add(AgentConversationModel(id="chat-a", username=_ALICE.username, title="a"))
            session.add(AgentConversationModel(id="chat-b", username=_BOB.username, title="b"))
            session.commit()
        datasets = DatasetLibraryStore(self.store.engine, PostgresDatasetBlobStore(self.store.engine))
        self.datasets = {}
        for name, owner, rows in (
            ("alice", _ALICE.username, [{"text": "a", "label": ""}]),
            ("bob_fits", _BOB.username, [{"text": "b", "label": "", "extra": 1}]),
            ("bob_short", _BOB.username, [{"body": "b"}]),
        ):
            staged = datasets.stage(rows, {})
            self.datasets[name] = datasets.commit_staged(
                owner_username=owner, name=name, source="upload", staged=staged
            ).id

    def as_user(self, user: AuthenticatedUser) -> None:
        """Switch the signed-in user.

        Args:
            user: The user.
        """
        self.user = user

    def artifact(self, *, kind: str = "html", content: str = _UI, dataset: str | None = "alice") -> str:
        """Create an artifact as Alice in her chat, bound to her dataset by default.

        Args:
            kind: The artifact kind.
            content: The code.
            dataset: The key of the dataset to bind, or None.

        Returns:
            The artifact id.
        """
        self.as_user(_ALICE)
        body = {"conversation_id": "chat-a", "kind": kind, "title": "Labeler", "content": content}
        if dataset is not None:
            body["dataset_id"] = self.datasets[dataset]
        response = self.client.post("/artifacts", json=body)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def share_to_bob(self, artifact_id: str) -> str:
        """Share an artifact from Alice to Bob and return the share id Bob sees.

        Args:
            artifact_id: Alice's artifact.

        Returns:
            The newest share id in Bob's notices.
        """
        self.as_user(_ALICE)
        response = self.client.post(
            "/artifact-library/shares", json={"artifact_id": artifact_id, "email": _BOB.username}
        )
        assert response.json() == {"result": "sent"}
        self.as_user(_BOB)
        return self.client.get("/artifact-library/shares/received").json()[-1]["id"]


@pytest.fixture
def harness() -> _Harness:
    """Build a harness.

    Returns:
        The harness.
    """
    return _Harness()


def test_the_four_agent_routes_are_the_ui_library_tools(harness: _Harness) -> None:
    """Only list, open, save and update carry the agent tag, with the tool names."""
    tools = {
        route.operation_id
        for route in harness.app.routes
        if getattr(route, "tags", None) == ["agent"] and route.path.startswith("/artifact-library")
    }
    assert tools == {"ui_library_list", "ui_library_open", "ui_library_save", "ui_library_update"}


def test_save_names_an_entry_and_a_later_save_adds_a_version(harness: _Harness) -> None:
    """A save names the auto-saved entry with the bound columns the code names; a later save adds a version."""
    artifact_id = harness.artifact()
    saved = harness.client.post("/artifact-library", json={"artifact_id": artifact_id, "title": "My labeler"}).json()
    assert saved["result"] == "saved"
    entry = saved["entry"]
    # The create already saved version 1 to the library, so the explicit save is version 2.
    assert (entry["title"], entry["kind"], entry["latest_version"], entry["columns"]) == (
        "My labeler",
        "html",
        2,
        ["text", "label"],
    )
    harness.client.post(f"/artifacts/{artifact_id}/rewrite", json={"content": "<p>v2</p>"})
    again = harness.client.post("/artifact-library", json={"artifact_id": artifact_id, "columns": []}).json()
    assert (again["entry"]["id"], again["entry"]["latest_version"]) == (entry["id"], 4)
    updated = harness.client.post(
        f"/artifact-library/{entry['id']}/versions", json={"artifact_id": artifact_id, "columns": ["text"]}
    ).json()
    assert (updated["entry"]["latest_version"], updated["entry"]["columns"]) == (5, ["text"])
    [listed] = harness.client.get("/artifact-library").json()
    assert listed["id"] == entry["id"]


@pytest.mark.parametrize("dataset", [None, "alice"])
def test_the_automatic_save_reads_the_code_only_for_a_bound_dataset(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, dataset: str | None
) -> None:
    """Without a dataset there is no column to look for, so the save does not load the artifact with its code.

    Args:
        harness: The app.
        monkeypatch: Counts the loads.
        dataset: The bound dataset, if any.
    """
    loads: list[str] = []
    real = ArtifactStore.get

    def get(store: ArtifactStore, username: str, artifact_id: str) -> ArtifactRecord:
        """Count one load.

        Args:
            store: The store.
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The artifact.
        """
        loads.append(artifact_id)
        return real(store, username, artifact_id)

    monkeypatch.setattr(ArtifactStore, "get", get)
    artifact_id = harness.artifact(dataset=dataset)
    harness.client.post(f"/artifacts/{artifact_id}/rewrite", json={"content": "<p>'text'</p>"})
    assert loads == ([artifact_id] * 2 if dataset else [])
    [entry] = harness.client.get("/artifact-library").json()
    assert (entry["latest_version"], entry["columns"]) == (2, ["text"] if dataset else [])


def test_the_last_automatic_save_has_the_columns_of_the_newest_code(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second write can commit and save before the first write saves. The entry keeps the second one's columns.

    Args:
        harness: The app.
        monkeypatch: Runs the second write between the first write and its save.
    """
    artifact_id = harness.artifact()
    path = f"/artifacts/{artifact_id}/rewrite"
    real = ArtifactStore.rewrite

    def rewrite(store: ArtifactStore, *args: Any, **kwargs: Any) -> ArtifactRecord:
        """Write, then let the second write run to its end.

        Args:
            store: The store.
            *args: The write's arguments.
            **kwargs: The write's keyword arguments.

        Returns:
            The first write's own result.
        """
        record = real(store, *args, **kwargs)
        monkeypatch.setattr(ArtifactStore, "rewrite", real)
        second = harness.client.post(path, json={"content": "<p>'label'</p>", "message_id": "turn"})
        assert second.status_code == 200
        return record

    monkeypatch.setattr(ArtifactStore, "rewrite", rewrite)
    assert harness.client.post(path, json={"content": "<p>'text'</p>", "message_id": "turn"}).status_code == 200
    [entry] = harness.client.get("/artifact-library").json()
    assert (entry["latest_version"], entry["columns"]) == (2, ["label"])


def test_a_version_of_another_kind_is_404(harness: _Harness) -> None:
    """A save of a markdown artifact to an html entry is 404 and adds no version."""
    entry = harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()}).json()["entry"]
    notes = harness.artifact(kind="markdown", content="# x", dataset=None)
    response = harness.client.post(f"/artifact-library/{entry['id']}/versions", json={"artifact_id": notes})
    assert (response.status_code, response.json()["code"]) == (404, "artifacts.not_found")
    [listed] = [item for item in harness.client.get("/artifact-library").json() if item["id"] == entry["id"]]
    assert (listed["kind"], listed["latest_version"]) == ("html", 2)


def test_a_full_library_gets_a_typed_result(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new entry above the limit answers ``library_full`` and saves nothing."""
    monkeypatch.setattr("core.storage.artifacts.MAX_LIBRARY_ENTRIES", 1)
    harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()})
    response = harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()})
    assert response.status_code == 200
    assert response.json() == {"result": "library_full", "entry": None, "limit": 200}
    assert len(harness.client.get("/artifact-library").json()) == 1


def test_entries_outlive_the_source_chat_artifact(harness: _Harness) -> None:
    """Deleting the source artifact keeps the entry and its code."""
    artifact_id = harness.artifact()
    entry_id = harness.client.post("/artifact-library", json={"artifact_id": artifact_id}).json()["entry"]["id"]
    assert harness.client.delete(f"/artifacts/{artifact_id}").status_code == 204
    opened = harness.client.post(f"/artifact-library/{entry_id}/open", json={"conversation_id": "chat-a"}).json()
    assert opened["result"] == "opened"
    assert harness.client.get(f"/artifacts/{opened['artifact']['id']}").json()["content"] == _UI


def test_open_on_a_dataset_checks_the_columns(harness: _Harness) -> None:
    """An open on a dataset that has the columns binds it, with no budget and no setup stage."""
    entry_id = harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()}).json()["entry"]["id"]
    fits = harness.client.post(
        f"/artifact-library/{entry_id}/open",
        json={"conversation_id": "chat-a", "dataset_id": harness.datasets["alice"]},
    ).json()
    assert fits["result"] == "opened"
    opened = fits["artifact"]
    assert (opened["dataset_id"], opened["conversation_id"]) == (harness.datasets["alice"], "chat-a")
    assert fits["setup"] is None
    artifact = harness.client.get(f"/artifacts/{opened['id']}").json()
    assert artifact["budget_cap_cents"] is None


def test_open_on_another_accounts_dataset_is_404(harness: _Harness) -> None:
    """An open on a dataset the caller does not own is 404 for the dataset."""
    entry_id = harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()}).json()["entry"]["id"]
    response = harness.client.post(
        f"/artifact-library/{entry_id}/open",
        json={"conversation_id": "chat-a", "dataset_id": harness.datasets["bob_fits"]},
    )
    assert (response.status_code, response.json()["code"]) == (404, "dataset.library.not_found")


def test_rename_and_delete(harness: _Harness) -> None:
    """Rename changes the name; delete removes the entry."""
    entry_id = harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()}).json()["entry"]["id"]
    renamed = harness.client.patch(f"/artifact-library/{entry_id}", json={"title": "New"}).json()
    assert renamed["title"] == "New"
    assert harness.client.delete(f"/artifact-library/{entry_id}").status_code == 204
    assert harness.client.get("/artifact-library").json() == []
    assert harness.client.delete(f"/artifact-library/{entry_id}").status_code == 404


def test_another_accounts_entry_artifact_and_share_are_404(harness: _Harness) -> None:
    """Bob gets 404 for Alice's entry, her artifact and her share controls."""
    artifact_id = harness.artifact()
    entry_id = harness.client.post("/artifact-library", json={"artifact_id": artifact_id}).json()["entry"]["id"]
    share_id = harness.share_to_bob(artifact_id)
    harness.as_user(_BOB)
    calls = [
        harness.client.patch(f"/artifact-library/{entry_id}", json={"title": "x"}),
        harness.client.delete(f"/artifact-library/{entry_id}"),
        harness.client.post(f"/artifact-library/{entry_id}/open", json={"conversation_id": "chat-b"}),
        harness.client.post(f"/artifact-library/{entry_id}/versions", json={"artifact_id": artifact_id}),
        harness.client.post("/artifact-library", json={"artifact_id": artifact_id}),
        harness.client.post("/artifact-library/shares", json={"artifact_id": artifact_id, "email": "c@example.test"}),
        harness.client.get("/artifact-library/shares/sent", params={"artifact_id": artifact_id}),
        harness.client.post(f"/artifact-library/shares/{share_id}/stop"),
        harness.client.get(f"/artifacts/{artifact_id}/setup"),
    ]
    assert [(r.status_code, r.json()["code"]) for r in calls] == [(404, "artifacts.not_found")] * len(calls)
    assert harness.client.get("/artifact-library").json() == []


def test_unknown_email_gets_the_same_answer(harness: _Harness) -> None:
    """A share to an email with no account answers as a share to a known one."""
    artifact_id = harness.artifact()
    known = harness.client.post("/artifact-library/shares", json={"artifact_id": artifact_id, "email": _BOB.username})
    unknown = harness.client.post(
        "/artifact-library/shares", json={"artifact_id": artifact_id, "email": "nobody@example.test"}
    )
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    sent = harness.client.get("/artifact-library/shares/sent", params={"artifact_id": artifact_id}).json()
    assert {row["status"] for row in sent} == {"pending"}


def test_a_decline_looks_like_an_unknown_email_to_the_owner(harness: _Harness) -> None:
    """The owner sees a declined share as pending, as a share to an unknown email, and can stop both."""
    artifact_id = harness.artifact()
    declined_id = harness.share_to_bob(artifact_id)
    assert harness.client.post(f"/artifact-library/shares/{declined_id}/decline").status_code == 204
    harness.as_user(_ALICE)
    harness.client.post("/artifact-library/shares", json={"artifact_id": artifact_id, "email": "nobody@example.test"})
    sent = harness.client.get("/artifact-library/shares/sent", params={"artifact_id": artifact_id}).json()
    declined, unknown = (
        {k: v for k, v in row.items() if k not in ("id", "recipient_email", "created_at")} for row in sent
    )
    assert declined == unknown == {"version_number": 1, "status": "pending", "responded_at": None}
    for row in sent:
        stopped = harness.client.post(f"/artifact-library/shares/{row['id']}/stop")
        assert (stopped.status_code, stopped.json()["status"]) == (200, "stopped")


@pytest.mark.parametrize("kind", ["markdown", "code", "svg", "diagram"])
def test_only_ui_kinds_can_be_shared(harness: _Harness, kind: str) -> None:
    """A kind that is not a labeling UI cannot be shared."""
    artifact_id = harness.artifact(kind=kind, content="x", dataset=None)
    response = harness.client.post(
        "/artifact-library/shares", json={"artifact_id": artifact_id, "email": _BOB.username}
    )
    assert (response.status_code, response.json()["code"]) == (404, "artifacts.not_found")


def test_shares_are_limited_to_twenty_an_hour(harness: _Harness) -> None:
    """The 21st share in an hour answers 429 with a retry time."""
    artifact_id = harness.artifact()
    for index in range(MAX_SHARES_PER_HOUR):
        body = {"artifact_id": artifact_id, "email": f"user{index}@example.test"}
        assert harness.client.post("/artifact-library/shares", json=body).status_code == 200
    response = harness.client.post(
        "/artifact-library/shares", json={"artifact_id": artifact_id, "email": _BOB.username}
    )
    assert (response.status_code, response.json()["code"]) == (429, "rate_limit.exceeded")
    # Every share is seconds old, so the wait is close to the whole hour.
    assert 3500 <= response.json()["params"]["retry_after"] <= 3600


def test_owner_stops_a_pending_share(harness: _Harness) -> None:
    """A stopped share leaves the receiver's notices and cannot be accepted."""
    artifact_id = harness.artifact()
    share_id = harness.share_to_bob(artifact_id)
    harness.as_user(_ALICE)
    stopped = harness.client.post(f"/artifact-library/shares/{share_id}/stop").json()
    assert stopped["status"] == "stopped"
    harness.as_user(_BOB)
    assert harness.client.get("/artifact-library/shares/received").json() == []
    assert harness.client.post(f"/artifact-library/shares/{share_id}/accept").status_code == 404


def test_receiver_sees_who_shares_and_declines(harness: _Harness) -> None:
    """The notice names the owner and the UI; a decline removes it and makes no entry."""
    share_id = harness.share_to_bob(harness.artifact())
    [notice] = harness.client.get("/artifact-library/shares/received").json()
    assert (notice["shared_by"], notice["title"], notice["kind"], notice["update"]) == (
        _ALICE.username,
        "Labeler",
        "html",
        False,
    )
    assert harness.client.post(f"/artifact-library/shares/{share_id}/decline").status_code == 204
    assert harness.client.get("/artifact-library/shares/received").json() == []
    assert harness.client.get("/artifact-library").json() == []


def test_accept_makes_an_entry_and_the_first_open_runs_the_setup_stage(harness: _Harness) -> None:
    """An accept makes a library entry with no chat; its open reports the code and waits for the setup."""
    share_id = harness.share_to_bob(harness.artifact())
    accepted = harness.client.post(f"/artifact-library/shares/{share_id}/accept").json()
    entry = accepted["entry"]
    assert (accepted["result"], entry["shared_by"], entry["columns"]) == ("saved", _ALICE.username, ["text", "label"])
    with Session(harness.store.engine) as session:
        assert session.query(AgentConversationModel).filter_by(username=_BOB.username).count() == 1
    short = harness.client.post(
        f"/artifact-library/{entry['id']}/open",
        json={"conversation_id": "chat-b", "dataset_id": harness.datasets["bob_short"]},
    ).json()
    assert short == {
        "result": "columns_do_not_fit",
        "missing_columns": ["text", "label"],
        "artifact": None,
        "setup": None,
    }
    opened = harness.client.post(
        f"/artifact-library/{entry['id']}/open",
        json={"conversation_id": "chat-b", "dataset_id": harness.datasets["bob_fits"]},
    ).json()
    setup = opened["setup"]
    assert (setup["state"], setup["network_enabled"]) == ("pending", False)
    assert setup["report"] == {
        "reads_data": True,
        "writes_data": True,
        "columns": ["text", "label"],
        "storage": False,
        "model_calls": False,
        "jobs": False,
        "network": True,
        "connectors": ["github"],
        "dynamic": False,
    }
    artifact_id = opened["artifact"]["id"]
    assert harness.client.get(f"/artifacts/{artifact_id}/setup").json() == setup
    with Session(harness.store.engine) as session:
        session.get(ArtifactModel, artifact_id).budget_id = "budget-x"
        session.commit()
    job = {"artifact_id": artifact_id, "kind": "script", "command": "echo hi", "files": {}, "network": True}
    assert harness.client.post("/artifact-jobs", json=job).status_code == 404
    reshare = {"artifact_id": artifact_id, "email": "someone@example.test"}
    assert harness.client.post("/artifact-library/shares", json=reshare).status_code == 404
    confirmed = harness.client.post(f"/artifacts/{artifact_id}/setup/confirm", json={"network": False}).json()
    assert (confirmed["state"], confirmed["network_enabled"]) == ("confirmed", False)
    started = harness.client.post("/artifact-jobs", json=job)
    assert started.status_code == 202, started.text
    assert started.json()["network"] is False


def test_a_later_share_is_an_update_that_reruns_the_setup(harness: _Harness) -> None:
    """A later share of the same UI shows as an update; its accept adds a version and the next open runs setup."""
    artifact_id = harness.artifact()
    entry_id = harness.client.post(f"/artifact-library/shares/{harness.share_to_bob(artifact_id)}/accept").json()[
        "entry"
    ]["id"]
    harness.as_user(_ALICE)
    harness.client.post(f"/artifacts/{artifact_id}/rewrite", json={"content": _UI + "<b>v2</b>"})
    share_id = harness.share_to_bob(artifact_id)
    [notice] = harness.client.get("/artifact-library/shares/received").json()
    assert notice["update"] is True
    updated = harness.client.post(f"/artifact-library/shares/{share_id}/accept").json()["entry"]
    assert (updated["id"], updated["latest_version"]) == (entry_id, 2)
    opened = harness.client.post(f"/artifact-library/{entry_id}/open", json={"conversation_id": "chat-b"}).json()
    assert opened["setup"]["state"] == "pending"
    assert harness.client.get(f"/artifacts/{opened['artifact']['id']}").json()["content"].endswith("<b>v2</b>")


def test_the_setup_report_reads_each_capability() -> None:
    """The static report names storage, model calls, jobs and each network form."""
    report = setup_report(
        "skynet.storage.set('k', 1); skynet.model.call({}); skynet.jobs.start({}); new WebSocket(u)", ["a"]
    )
    assert (report.storage, report.model_calls, report.jobs, report.network) == (True, True, True, True)
    assert (report.reads_data, report.writes_data, report.connectors, report.columns) == (False, False, [], ["a"])
    assert setup_report("<p>hello</p>", []).network is False


def test_the_setup_report_flags_an_app_whose_manifest_asks_for_the_network() -> None:
    """An app manifest with ``"network": true`` reports the network, also with no network call in its code."""
    asks = json.dumps({"manifest": {"build": "npm run build", "network": True}, "files": {"a.js": "1"}})
    assert setup_report(asks, []).network is True
    offline = json.dumps({"manifest": {"build": "npm run build"}, "files": {"a.js": "1"}})
    assert setup_report(offline, []).network is False


@pytest.mark.parametrize(
    "code",
    [
        "eval(source)",
        "new Function('return 1')()",
        "await import(url)",
        "window.skynet[name]({})",
        "skynet.data [method]()",
        "window['skynet'].data.read()",
    ],
)
def test_the_setup_report_marks_code_that_builds_its_calls(code: str) -> None:
    """Code the scan cannot read through is marked as one that may use any capability."""
    assert setup_report(code, []).dynamic is True


def test_the_setup_report_does_not_mark_plain_bridge_calls() -> None:
    """Plain bridge calls and words that only contain a marker leave the flag off."""
    assert setup_report("await window.skynet.data.read({}); retrieval(x); const items = [1]", []).dynamic is False
