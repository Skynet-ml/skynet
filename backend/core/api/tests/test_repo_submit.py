"""Tests for ``POST /blackbox/run``: repository runs only, stored as legacy black-box runs."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

from ...config import settings
from ...constants import OPTIMIZATION_TYPE_BLACKBOX, PAYLOAD_OVERVIEW_SOURCE_DATASET_ID
from ...i18n import t_locale
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...models.blackbox import BLACKBOX_MODULE_NAME
from ...service_gateway.agents import folder_workspace
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.models import DatasetShareGrantModel
from ..auth import AuthenticatedUser
from ..routers import submissions as _sub_mod
from ..routers import wizard_preflight as _preflight
from .conftest import bypass_auth
from .test_submissions_router import _FakeJobStore, make_client


def repo_payload(**overrides: Any) -> dict:
    """Build a valid repository run body.

    Args:
        **overrides: Top-level keys to replace.

    Returns:
        The request body.
    """
    body: dict[str, Any] = {
        "name": "repo-run",
        "objective": "Make the tests pass.",
        "recipe": "repo",
        "scorer": {"kind": "python", "metric_code": "def score(repo_path, case=None):\n    return 1.0"},
        "strategy": {"mode": "single", "engine": "gepa"},
        "target": {
            "kind": "repo",
            "repo": {
                "provider": "github",
                "repository": "example/site",
                "branch": "main",
                "commit": "0" * 40,
                "editable_paths": ["src", "README.md"],
            },
            "setup_command": "npm ci",
        },
        "reflection_model_config": {"name": "openai/gpt-4o"},
    }
    body.update(overrides)
    return body


@pytest.fixture
def client_and_store(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _FakeJobStore]:
    """Build a funded client whose scorer load check is a no-op.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The test client and its fake store.
    """
    store = _FakeJobStore()
    client = make_client(store, monkeypatch=monkeypatch)
    monkeypatch.setattr(_sub_mod, "validate_blackbox_payload", lambda payload: None)
    return client, store


def test_repo_run_is_stored_with_its_target(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """A repository run keeps repo, commit, editable paths and setup command in the stored payload."""
    client, store = client_and_store

    resp = client.post("/blackbox/run", json=repo_payload())

    assert resp.status_code == 201, resp.json()
    body = resp.json()
    row = store._jobs[body["optimization_id"]]
    target = row["payload"]["target"]
    assert target["kind"] == "repo"
    assert target["repo"]["repository"] == "example/site"
    assert target["repo"]["commit"] == "0" * 40
    assert target["repo"]["editable_paths"] == ["src", "README.md"]
    assert target["setup_command"] == "npm ci"
    assert row["overview"]["optimization_type"] == OPTIMIZATION_TYPE_BLACKBOX
    assert row["overview"]["optimizer_name"] == "gepa"
    assert body["module_name"] == BLACKBOX_MODULE_NAME


def test_a_run_name_with_half_a_character_gets_an_answer(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """The answer is UTF-8, so half a character in the name must not break it after the run is stored."""
    client, _ = client_and_store

    resp = client.post(
        "/blackbox/run",
        content=json.dumps(repo_payload(name="שלום\x00 😀\ud83d")),
        headers={"Content-Type": "application/json"},
    )

    assert resp.status_code == 201
    assert resp.json()["name"] == "שלום 😀?"


def test_repo_run_keeps_its_hardening_job_id(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """The setup's hardening job id reaches the stored payload, where the publish reads it (SKY-373)."""
    client, store = client_and_store

    resp = client.post("/blackbox/run", json=repo_payload(hardening_job_id="hardening-1"))

    assert resp.status_code == 201, resp.json()
    assert store._jobs[resp.json()["optimization_id"]]["payload"]["hardening_job_id"] == "hardening-1"


def test_repo_run_without_a_hardening_job_stores_none(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """A run with no hardening job submits as before, with no job id."""
    client, store = client_and_store

    resp = client.post("/blackbox/run", json=repo_payload())

    assert resp.status_code == 201, resp.json()
    assert store._jobs[resp.json()["optimization_id"]]["payload"]["hardening_job_id"] is None


def test_a_rest_run_cannot_store_an_mcp_contract(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """Only the MCP draft flow stores ``mcp``; a REST draft contract is the setup screen's (SKY-693)."""
    client, store = client_and_store
    body = repo_payload()
    body["target"]["repo"]["draft_files"] = {"ascent.toml": "version = 1\n"}
    body["target"]["repo"]["draft_base"] = "0" * 40
    body["target"]["repo"]["contract_source"] = "mcp"

    resp = client.post("/blackbox/run", json=body)

    assert resp.status_code == 201, resp.json()
    assert store._jobs[resp.json()["optimization_id"]]["payload"]["target"]["repo"]["contract_source"] == "setup_screen"


def test_repo_run_binds_its_setup_chat_outside_the_payload(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setup chat id goes to the ownership-checked bind, never into the stored payload."""
    client, store = client_and_store
    binds: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        _sub_mod,
        "_bind_setup_chat",
        lambda _store, optimization_id, username, conversation_id: binds.append(
            (optimization_id, username, conversation_id)
        ),
    )

    resp = client.post("/blackbox/run", json=repo_payload(conversation_id="chat-1"))

    assert resp.status_code == 201, resp.json()
    optimization_id = resp.json()["optimization_id"]
    assert binds == [(optimization_id, store._jobs[optimization_id]["payload"]["username"], "chat-1")]
    assert store._jobs[optimization_id]["payload"]["conversation_id"] is None


def test_repo_run_with_a_setup_chat_deletes_its_folder_copy(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The submit closes the setup chat's folder copy (SKY-997), and leaves other chats' copies."""
    client, _ = client_and_store
    monkeypatch.setattr(_sub_mod, "_bind_setup_chat", lambda *_args: None)
    closed: list[str] = []
    copies = {key: SimpleNamespace(close=lambda key=key: closed.append(key)) for key in ("chat-1", "chat-2")}
    monkeypatch.setattr(folder_workspace, "_WORKSPACES", copies)
    monkeypatch.setattr(folder_workspace, "_KEY_LOCKS", {})

    resp = client.post("/blackbox/run", json=repo_payload(conversation_id="chat-1"))

    assert resp.status_code == 201, resp.json()
    assert closed == ["chat-1"]
    assert list(copies) == ["chat-2"]


def test_repo_run_without_a_setup_chat_binds_nothing(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run submitted with no setup chat makes no bind."""
    client, _store = client_and_store
    binds: list[str] = []
    monkeypatch.setattr(_sub_mod, "_bind_setup_chat", lambda *args: binds.append(args[1]))

    resp = client.post("/blackbox/run", json=repo_payload())

    assert resp.status_code == 201, resp.json()
    assert binds == []


@pytest.mark.parametrize("target", [{"kind": "text"}, {"kind": "agent", "model": "m"}])
def test_non_repository_target_is_rejected(client_and_store: tuple[Any, _FakeJobStore], target: dict[str, str]) -> None:
    """Refuse a text or agent target with a 422 that says every run optimizes a repository (SKY-834).

    Args:
        client_and_store: The API client and its job store.
        target: The retired target that the request names.
    """
    client, store = client_and_store

    resp = client.post("/blackbox/run", json=repo_payload(target=target))

    assert resp.status_code == 422
    assert "Every run optimizes a repository" in resp.text
    assert store._jobs == {}


def _local_body(folder: Path, **overrides: Any) -> dict:
    """Build a run body whose source is a folder on this computer.

    Args:
        folder: The folder.
        **overrides: Top-level keys to replace.

    Returns:
        The request body.
    """
    body = repo_payload(**overrides)
    body["target"]["repo"] = {"provider": "local", "path": str(folder), "editable_paths": ["."]}
    return body


@pytest.mark.parametrize("picked", [False, True], ids=["not-picked", "picked"])
def test_a_local_run_needs_a_folder_the_user_picked(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, picked: bool
) -> None:
    """The run submit refuses a local folder off the picked list and asks to pick it again (SKY-1007).

    Args:
        client_and_store: The API client and its job store.
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Test directory.
        picked: Whether the run's folder is on the picked list.
    """
    client, store = client_and_store
    folder = tmp_path / "project"
    folder.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(folder)] if picked else []))
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(state))

    resp = client.post("/blackbox/run", json=_local_body(folder))

    if picked:
        # The run passes the folder check and stops at a later gate (this body names a managed model).
        assert resp.json()["code"] == "models.managed_unavailable_local", resp.text
    else:
        assert resp.status_code == 400, resp.text
        assert resp.json()["code"] == "local.folder_not_picked"
        assert "Pick the folder again." in t_locale("en", "local.folder_not_picked")
        assert store._jobs == {}


@pytest.mark.parametrize(
    ("local_mode", "provider"), [(True, "vercel"), (False, None)], ids=["remote-provider", "hosted-deployment"]
)
def test_a_local_folder_is_refused_on_a_remote_sandbox(
    client_and_store: tuple[Any, _FakeJobStore],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    local_mode: bool,
    provider: str | None,
) -> None:
    """The request check refuses a local folder on a remote box or outside the local stack (SKY-990).

    In local mode the default provider is ``docker``, so a run that names no
    provider stays on this computer.

    Args:
        client_and_store: The API client and its job store.
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: The folder the run names.
        local_mode: Whether this deployment is the desktop local stack.
        provider: The sandbox provider the run names.
    """
    client, store = client_and_store
    monkeypatch.setattr(settings, "local_mode", local_mode)

    resp = client.post("/blackbox/run", json=_local_body(tmp_path, sandbox_provider=provider))

    assert resp.status_code == 422
    assert "A local folder runs only on this computer." in resp.text
    assert store._jobs == {}


def test_novelty_byok_preflight_and_submit_agree(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject the same unsupported reflection route at both HTTP boundaries."""
    client, store = client_and_store
    view = SimpleNamespace(provider="anthropic", api_base=None, status="verified")
    vault = SimpleNamespace(has_verified_connection=lambda *_: True, run_keys=lambda *_, **__: [view])
    monkeypatch.setattr(_sub_mod, "ProviderKeyVault", lambda **kwargs: vault)
    monkeypatch.setattr(_preflight, "enforce_submission_rate", lambda *_: None)
    client.app.include_router(_preflight.create_wizard_preflight_router(job_store=store))
    payload = repo_payload(
        reflection_model_config={"name": "anthropic/claude-sonnet-4", "token_source": "byok"},
        strategy={"mode": "single", "engine": "shinka_evolve"},
        shinka={"novelty": True},
    )
    setup = client.post(
        "/wizard/preflight",
        json={
            "workflow": "anything",
            "scope": "execution",
            "payload": payload,
            "execution_budget_id": "draft",
            "execution_budget_revision": 1,
            "locale": "he",
        },
    )
    submit = client.post("/blackbox/run", json=payload)
    assert setup.status_code == submit.status_code == 400
    assert setup.json()["code"] == submit.json()["code"] == "submission.byok_novelty_unsupported"
    assert setup.json()["detail"] == t_locale("he", "submission.byok_novelty_unsupported")
    assert not store._jobs


def test_scorer_that_does_not_load_is_a_400(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scorer the validator rejects never queues a job."""
    client, store = client_and_store

    def _reject(payload: Any) -> None:
        """Fail validation the way a broken scorer does.

        Args:
            payload: The request being validated.

        Raises:
            ServiceError: Always.
        """
        raise _sub_mod.ServiceError("scorer does not load")

    monkeypatch.setattr(_sub_mod, "validate_blackbox_payload", _reject)

    resp = client.post("/blackbox/run", json=repo_payload())

    assert resp.status_code == 400
    assert store._jobs == {}


def test_staged_dataset_becomes_repo_cases(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """A staged dataset reaches the stored run as cases, mapped by its columns."""
    client, store = client_and_store
    staged_id = store.stage_dataset("alice", "pages.csv", [{"url": "/", "note": "home"}, {"url": "/a", "note": "a"}])

    resp = client.post(
        "/blackbox/run",
        json=repo_payload(staged_dataset_id=staged_id, input_fields=["url"], expected_field=None),
    )

    assert resp.status_code == 201, resp.json()
    payload = store._jobs[resp.json()["optimization_id"]]["payload"]
    assert payload["cases"] == [
        {"input": {"url": "/"}, "expected": None},
        {"input": {"url": "/a"}, "expected": None},
    ]
    assert payload["staged_dataset_id"] is None


class _CapturedError(Exception):
    """Stop the setup check once its payload is known."""


def test_evaluation_check_reads_the_staged_dataset(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The evaluation setup check dry-runs the scorer on the staged rows, not on no case.

    Args:
        client_and_store: Funded client and its fake job store.
        monkeypatch: Captures the setup check's payload.
    """
    client, store = client_and_store
    seen: dict[str, Any] = {}

    def capture(request: Any, *_args: Any) -> Any:
        """Record the payload the check would run.

        Args:
            request: The preflight request after the router prepared it.
            *_args: The user and the store.

        Raises:
            _CapturedError: Always, to end the request.
        """
        seen.update(request.payload)
        raise _CapturedError

    monkeypatch.setattr(_preflight, "enforce_submission_rate", lambda *_: None)
    monkeypatch.setattr(_preflight, "run_preflight", capture)
    monkeypatch.setattr(_preflight, "_require_budget_lease", lambda *args: None)
    client.app.include_router(_preflight.create_wizard_preflight_router(job_store=store))
    staged_id = store.stage_dataset("alice", "pages.csv", [{"url": "/", "note": "home"}])
    body = {
        "workflow": "anything",
        "scope": "evaluation",
        "payload": repo_payload(staged_dataset_id=staged_id, input_fields=["url"], expected_field=None),
        "execution_budget_id": "draft",
        "execution_budget_revision": 1,
    }
    resp = client.post("/wizard/preflight", json=body)
    assert seen, resp.text
    assert seen["cases"] == [{"input": {"url": "/"}, "expected": None}]
    assert "staged_dataset_id" not in seen


def test_unknown_staged_dataset_is_a_400(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """A staged id the caller does not own never queues a job."""
    client, store = client_and_store
    other = store.stage_dataset("bob", "x.csv", [{"url": "/"}])

    resp = client.post("/blackbox/run", json=repo_payload(staged_dataset_id=other))

    assert resp.status_code == 400
    assert resp.json()["code"] == "submission.staged_dataset_not_found"
    assert store._jobs == {}


_ALICE_MEMBER = AuthenticatedUser(username="alice", role="user", groups=())


def _library_dataset(store: _FakeJobStore, owner: str, rows: list[dict]) -> str:
    """Save rows as a library dataset that ``owner`` owns.

    Args:
        store: Fake job store whose engine holds the dataset tables.
        owner: Owner of the new dataset.
        rows: The dataset rows.

    Returns:
        The new dataset id.
    """
    library = DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine))
    staged = library.stage(rows, {})
    return library.commit_staged(owner_username=owner, name="pages", source="upload", staged=staged).id


def test_library_dataset_becomes_repo_cases_and_is_recorded(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """An owned library dataset reaches the run as cases, and the overview records its id (SKY-1060)."""
    client, store = client_and_store
    # A member, not the admin test user, so ownership alone grants the read.
    bypass_auth(client.app, user=_ALICE_MEMBER)
    dataset_id = _library_dataset(store, "alice", [{"url": "/", "note": "home"}, {"url": "/a", "note": "a"}])

    resp = client.post(
        "/blackbox/run",
        json=repo_payload(source_dataset_id=dataset_id, input_fields=["url"], expected_field="note"),
    )

    assert resp.status_code == 201, resp.json()
    row = store._jobs[resp.json()["optimization_id"]]
    assert row["payload"]["cases"] == [
        {"input": {"url": "/"}, "expected": {"note": "home"}},
        {"input": {"url": "/a"}, "expected": {"note": "a"}},
    ]
    assert row["payload"]["source_dataset_id"] is None
    assert row["overview"][PAYLOAD_OVERVIEW_SOURCE_DATASET_ID] == dataset_id
    assert row["overview"]["dataset_rows"] == 2


def test_run_without_a_library_dataset_records_no_source(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """A run with no library dataset keeps the overview free of a source id."""
    client, store = client_and_store

    resp = client.post("/blackbox/run", json=repo_payload())

    assert resp.status_code == 201, resp.json()
    assert PAYLOAD_OVERVIEW_SOURCE_DATASET_ID not in store._jobs[resp.json()["optimization_id"]]["overview"]


def test_shared_library_dataset_is_readable_by_a_viewer(client_and_store: tuple[Any, _FakeJobStore]) -> None:
    """A viewer grant is enough to run on another account's dataset."""
    client, store = client_and_store
    bypass_auth(client.app, user=_ALICE_MEMBER)
    dataset_id = _library_dataset(store, "bob", [{"url": "/"}])
    with Session(store.engine) as session:
        session.add(
            DatasetShareGrantModel(dataset_id=dataset_id, grantee_username="alice", role="viewer", created_by="bob")
        )
        session.commit()

    resp = client.post("/blackbox/run", json=repo_payload(source_dataset_id=dataset_id))

    assert resp.status_code == 201, resp.json()
    row = store._jobs[resp.json()["optimization_id"]]
    assert row["payload"]["cases"] == [{"input": {"url": "/"}, "expected": None}]
    assert row["overview"][PAYLOAD_OVERVIEW_SOURCE_DATASET_ID] == dataset_id


@pytest.mark.parametrize("missing", [False, True], ids=["another-account", "unknown-id"])
def test_unreadable_library_dataset_is_a_404(client_and_store: tuple[Any, _FakeJobStore], missing: bool) -> None:
    """A library dataset the caller cannot read never queues a job, and its existence does not leak.

    Args:
        client_and_store: Funded client and its fake job store.
        missing: Send an id that names no dataset, instead of another account's dataset.
    """
    client, store = client_and_store
    bypass_auth(client.app, user=_ALICE_MEMBER)
    dataset_id = "0" * 32 if missing else _library_dataset(store, "bob", [{"url": "/"}])

    resp = client.post("/blackbox/run", json=repo_payload(source_dataset_id=dataset_id))

    assert resp.status_code == 404
    assert resp.json()["code"] == "dataset.library.not_found"
    assert store._jobs == {}


@pytest.mark.parametrize(
    "other",
    [{"cases": [{"input": {"url": "/"}, "expected": None}]}, {"staged_dataset_id": "staged-1"}],
    ids=["cases", "staged"],
)
def test_library_dataset_with_another_dataset_is_a_422(
    client_and_store: tuple[Any, _FakeJobStore], other: dict
) -> None:
    """A run sends one dataset, so a library id with inline cases or a staged id is refused.

    Args:
        client_and_store: Funded client and its fake job store.
        other: The second dataset the request also sends.
    """
    client, store = client_and_store

    resp = client.post("/blackbox/run", json=repo_payload(source_dataset_id="ds-1", **other))

    assert resp.status_code == 422
    assert store._jobs == {}


def _capture_preflight(client: Any, store: _FakeJobStore, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Mount the setup check so it records the payload it would run.

    Args:
        client: Test client to mount the check router on.
        store: Fake job store the router reads.
        monkeypatch: Replaces the rate limit, budget gate and the check itself.

    Returns:
        The dict the check fills with its payload.
    """
    seen: dict[str, Any] = {}

    def capture(request: Any, *_args: Any) -> Any:
        """Record the payload the check would run.

        Args:
            request: The preflight request after the router prepared it.
            *_args: The user and the store.

        Raises:
            _CapturedError: Always, to end the request.
        """
        seen.update(request.payload)
        raise _CapturedError

    monkeypatch.setattr(_preflight, "enforce_submission_rate", lambda *_: None)
    monkeypatch.setattr(_preflight, "run_preflight", capture)
    monkeypatch.setattr(_preflight, "_require_budget_lease", lambda *args: None)
    client.app.include_router(_preflight.create_wizard_preflight_router(job_store=store))
    return seen


def _preflight_body(scope: str, payload: dict) -> dict:
    """Build a setup check request body.

    Args:
        scope: ``execution`` or ``evaluation``.
        payload: The run request the check reads.

    Returns:
        The request body.
    """
    return {
        "workflow": "anything",
        "scope": scope,
        "payload": payload,
        "execution_budget_id": "draft",
        "execution_budget_revision": 1,
    }


def test_evaluation_check_reads_the_library_dataset(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The evaluation setup check dry-runs the scorer on the library rows, as submit inlines them.

    Args:
        client_and_store: Funded client and its fake job store.
        monkeypatch: Captures the setup check's payload.
    """
    client, store = client_and_store
    seen = _capture_preflight(client, store, monkeypatch)
    # A member, not the admin test user, so ownership alone grants the read.
    bypass_auth(client.app, user=_ALICE_MEMBER)
    dataset_id = _library_dataset(store, "alice", [{"url": "/", "note": "home"}])
    payload = repo_payload(source_dataset_id=dataset_id, input_fields=["url"], expected_field=None)
    client.post("/wizard/preflight", json=_preflight_body("evaluation", payload))
    assert seen["cases"] == [{"input": {"url": "/"}, "expected": None}]
    assert "source_dataset_id" not in seen


def test_execution_check_and_submit_inline_the_same_library_rows(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The execution check fingerprints the same cases that submit stores, so its evidence stays current.

    Args:
        client_and_store: Funded client and its fake job store.
        monkeypatch: Captures the setup check's payload.
    """
    client, store = client_and_store
    seen = _capture_preflight(client, store, monkeypatch)
    # A member, not the admin test user, so ownership alone grants the read.
    bypass_auth(client.app, user=_ALICE_MEMBER)
    dataset_id = _library_dataset(store, "alice", [{"url": "/", "note": "home"}])
    payload = repo_payload(source_dataset_id=dataset_id, input_fields=["url"], expected_field="note")

    client.post("/wizard/preflight", json=_preflight_body("execution", payload))
    resp = client.post("/blackbox/run", json=payload)

    assert resp.status_code == 201, resp.json()
    stored = store._jobs[resp.json()["optimization_id"]]["payload"]
    assert seen["cases"] == stored["cases"] == [{"input": {"url": "/"}, "expected": {"note": "home"}}]
    assert seen["source_dataset_id"] is None
    assert seen["staged_dataset_id"] is None


@pytest.mark.parametrize(
    "other",
    [
        {"source_dataset_id": "ds-1", "cases": [{"input": {"url": "/"}, "expected": None}]},
        {"source_dataset_id": "ds-1", "staged_dataset_id": "staged-1"},
        {"source_dataset_id": 7},
        {"source_dataset_id": ""},
        {"source_dataset_id": "x" * 65},
        {"staged_dataset_id": ""},
        {"source_dataset_id": "ds-1", "input_fields": "url"},
        {"staged_dataset_id": "staged-1", "input_fields": "url"},
        {"source_dataset_id": "ds-1", "expected_field": 7},
    ],
    ids=[
        "cases",
        "staged",
        "not-a-string",
        "empty",
        "too-long",
        "empty-staged",
        "fields-string",
        "staged-fields-string",
        "expected-not-a-string",
    ],
)
def test_evaluation_check_refuses_a_bad_dataset_reference(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch, other: dict
) -> None:
    """The evaluation check refuses what submit refuses, so it never passes a run that submit rejects.

    Args:
        client_and_store: Funded client and its fake job store.
        monkeypatch: Captures the setup check's payload.
        other: The dataset reference and anything sent with it.
    """
    client, store = client_and_store
    seen = _capture_preflight(client, store, monkeypatch)

    resp = client.post("/wizard/preflight", json=_preflight_body("evaluation", repo_payload(**other)))

    assert resp.status_code == 422
    assert seen == {}


def test_empty_library_dataset_is_a_422(
    client_and_store: tuple[Any, _FakeJobStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A readable dataset with no rows is refused as empty, not reported as missing.

    Args:
        client_and_store: Funded client and its fake job store.
        monkeypatch: Makes the saved dataset read back with no rows.
    """
    client, store = client_and_store
    # A member, not the admin test user, so ownership alone grants the read.
    bypass_auth(client.app, user=_ALICE_MEMBER)
    dataset_id = _library_dataset(store, "alice", [{"url": "/"}])
    monkeypatch.setattr(DatasetLibraryStore, "get_rows", lambda self, dataset_id: [])

    resp = client.post("/blackbox/run", json=repo_payload(source_dataset_id=dataset_id))

    assert resp.status_code == 422
    assert resp.json()["code"] == "dataset.profile.empty"
    assert store._jobs == {}
