"""Verify the server's run setup review and submit, on real job, wallet and draft tables (SKY-1718)."""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from core.api import setup_draft_request
from core.api.errors import DomainError
from core.api.routers import submissions
from core.api.routers.setup_draft import (
    AGENT_CLIENT_ID,
    claim_setup_submit,
    create_setup_draft_router,
    hold_agent_setup_lock,
    load_chat_setup_draft,
    renew_setup_submit,
    save_chat_setup_draft,
)
from core.api.setup_draft_request import (
    DRAFT_FIELDS,
    SetupModelPayment,
    create_setup_draft_submit_router,
    declared_metric_model,
    load_run_setup,
    read_wizard_state,
    run_request_body,
    service_secret_hosts,
    with_scorer_imports,
)
from core.config import app_env
from core.connectors.saved_secrets import SavedSecretStore, SavedSecretView
from core.connectors.transport import SecondaryLimitError
from core.i18n_en import ENGLISH_MESSAGES
from core.models import BlackboxRunRequest
from core.storage.models import (
    AgentConversationModel,
    Base,
    BillingProviderKeyModel,
    ExecutionBudgetModel,
    JobModel,
    SetupDraftModel,
)
from core.storage.usage import StorageUsage

from . import test_protected_submissions
from .test_protected_submissions import _Harness, harness

__all__ = ["harness"]

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
_CONTRACTS = Path(__file__).parents[4] / "contracts" / "run-setup"
_CASES: dict[str, Any] = json.loads((_CONTRACTS / "cases.json").read_text(encoding="utf-8"))
_CASE = {case["name"]: case for case in _CASES["cases"]}
_REVIEW = "/wizard/setup-draft/review"
_SUBMIT = "/wizard/setup-draft/submit"
_DRAFT = "/wizard/setup-draft"
_CONTRACT = 'version = 1\n[paths]\neditable = ["src"]\n[run]\nentry = "src/run.py:main"\n'
_SERVICES = _CONTRACT + '[services.maps]\nurl = "https://maps.example.com/mcp"\nheaders = { K = "${MAPS_KEY}" }\n'
_MANAGED = [{"role": "reflection_model", "token_source": "managed"}]
_KEY = [{"role": "reflection_model", "token_source": "byok", "byok_provider": "openrouter"}]


def _state(**parts: dict[str, Any]) -> dict[str, Any]:
    """Build a wizard state from the contract's base state.

    Args:
        **parts: Fields to change, by the part of the state.

    Returns:
        The state.
    """
    base = copy.deepcopy(_CASES["base"])
    return {**base, **{part: {**base[part], **fields} for part, fields in parts.items()}}


def _secret(entry: dict[str, Any]) -> SavedSecretView:
    """Read a saved secret of the contract.

    Args:
        entry: The secret's id, name and hosts.

    Returns:
        The store's view of it.
    """
    now = datetime.now(UTC)
    return SavedSecretView(
        id=entry["id"], name=entry["name"], allowed_hosts=tuple(entry["allowed_hosts"]), created_at=now, updated_at=now
    )


@pytest.fixture(autouse=True)
def _offered_sandboxes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offer the contract's sandbox providers and each engine, which a test host has no credentials for.

    Args:
        monkeypatch: Replaces the deployment's lists.
    """
    offered = _CASES["sandboxProviders"]["providers"]
    monkeypatch.setattr(setup_draft_request, "offered_providers", lambda _settings: offered)
    engines = [SimpleNamespace(id=name, available=True) for name in ("gepa", "best_of_n", "autoresearch")]
    catalog = SimpleNamespace(auto_available=True, engines=engines)
    monkeypatch.setattr(setup_draft_request, "engine_catalog", lambda: catalog)


@pytest.mark.parametrize("name", list(_CASE))
def test_each_fixture_gives_the_same_request_as_the_browser(name: str) -> None:
    """The Python mapping gives the request that the TypeScript test also checks, and the run route takes it."""
    case = _CASE[name]
    setup = load_run_setup(_state(**case["state"]), lambda _repo: lambda path: case["repoFiles"].get(path, ""))
    assert (setup.unsupported, setup.missing) == ([], [])
    assert setup.metric_command == case["metricCommand"]
    setup_draft_request._apply_payments(setup, [SetupModelPayment(**payment) for payment in case["payments"]])

    body = run_request_body(
        setup.state,
        username=_CASES["username"],
        max_cost_cents=case["maxCostCents"],
        saved_secrets=[_secret(entry) for entry in case["savedSecrets"]],
        metric_command=setup.metric_command,
        sandbox_provider=setup_draft_request._sandbox_provider(setup.state["optimizer"].get("sandboxProvider")),
    )

    assert body == case["request"]
    BlackboxRunRequest.model_validate(body)


def test_the_server_knows_each_field_of_the_contract() -> None:
    """The field list equals the one that the TypeScript test compares with the wizard's types."""
    listed = json.loads((_CONTRACTS / "draft-fields.json").read_text(encoding="utf-8"))
    assert {part: list(fields) for part, fields in DRAFT_FIELDS.items()} == listed


_REPO = _CASES["base"]["task"]["repo"]


@pytest.mark.parametrize(
    ("parts", "unsupported"),
    [
        ({"task": {"repo": {**_REPO, "localPath": "/work/site"}}}, "local_folder"),
        ({"task": {"repo": {**_REPO, "provider": "bitbucket"}}}, "repo_provider"),
        (
            {"task": {"repo": {**_REPO, "secrets": [{"name": "TOKEN", "value": "", "allowedHosts": ""}]}}},
            "typed_secrets",
        ),
        ({"task": {"newField": "x"}}, "task.newField"),
        ({"task": {"objective": ["x"]}}, "task.objective"),
        ({"optimizer": {"choice": "shinka_evolve"}}, "engine"),
        ({"optimizer": {"proposer": {"subscription_cli": "codex-cli"}}}, "subscription_cli"),
        ({"optimizer": {"budget": {"max_hours": 3}}}, "optimizer.budget"),
        ({"optimizer": {"maxCostCents": True}}, "optimizer.maxCostCents"),
        ({"optimizer": {"reflectionModel": {"name": 3}}}, "reflectionModel"),
        ({"workspace": {"deleted": ["src/old.py"]}}, "deleted_files"),
        ({"workspace": {"files": {"a.py": 1}}}, "workspace.files"),
        ({"inputs": {"mode": "many"}}, "inputs.mode"),
        ({"inputs": {"cases": ["x"]}}, "cases"),
        ({"inputs": {"split": {"train": 1}}}, "inputs.split"),
    ],
)
def test_a_part_that_the_mapping_does_not_support_is_named(parts: dict[str, Any], unsupported: str) -> None:
    """An unknown field, a wrong type or a web-only feature is named, and its repository is not read."""

    def no_read(_repo: Any) -> Callable[[str], str | None]:
        """Fail when an unsupported draft reaches the repository host."""
        raise AssertionError("read")

    setup = load_run_setup(_state(**parts), no_read)
    assert unsupported in setup.unsupported


def test_local_mode_is_not_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    """The desktop app's own server refuses, because its runs need the wizard's local steps."""
    monkeypatch.setattr(setup_draft_request.settings, "local_mode", True)
    assert load_run_setup(_state(), lambda _repo: lambda _path: _CONTRACT).unsupported == ["local_mode"]


@pytest.mark.parametrize(
    ("parts", "files", "missing"),
    [
        ({"task": {"objective": "\ufeff "}}, {"ascent.toml": _CONTRACT}, ["task_objective"]),
        ({"workspace": {"metricCode": ""}}, {"ascent.toml": _CONTRACT}, ["metric_code"]),
        # The slider has no contract check. The setup check of the run decides on a missing or unreadable file.
        ({}, {}, []),
        ({}, {"ascent.toml": " \n"}, []),
        ({}, {"ascent.toml": None}, []),
        ({"workspace": {"metricCode": ""}}, {}, ["metric_code"]),
        ({"workspace": {"metricCode": ""}}, {"metric.py": "M = 1"}, []),
        ({"workspace": {"metricCode": ""}}, {"ascent.toml": None, "metric.py": "M = 1"}, []),
        ({"workspace": {"metricCode": ""}}, {"ascent.toml": "[metric\n", "metric.py": "M = 1"}, ["ascent_toml"]),
        ({"task": {"repo": {**_REPO, "repository": "site"}}}, {}, ["repository"]),
        ({"task": {"repo": {**_REPO, "repository": "group/sub/site"}}}, {}, ["repository"]),
        ({"task": {"repo": {**_REPO, "commit": "main"}}}, {}, ["commit"]),
        ({"workspace": {"files": {"ascent.toml": "[metric\n"}}}, {}, ["ascent_toml"]),
        ({"task": {"repo": {**_REPO, "editablePaths": [" "]}}}, {"ascent.toml": _CONTRACT}, ["editable_paths"]),
        ({"inputs": {"mode": None}}, {"ascent.toml": _CONTRACT}, ["data_mode"]),
        ({"task": {"needsData": True}}, {"ascent.toml": _CONTRACT}, ["dataset", "input_fields"]),
        (
            {
                "task": {"needsData": True},
                "inputs": {
                    "mode": "pairs",
                    "sourceDatasetId": "ds",
                    "rowCount": 5,
                    "inputFields": ["a"],
                    "expectedField": "a",
                    "split": {"train": 0.5, "val": 0.1, "test": 0.1},
                },
            },
            {"ascent.toml": _CONTRACT},
            ["input_fields", "split"],
        ),
    ],
)
def test_the_missing_fields_are_those_that_hold_the_web_slider(
    parts: dict[str, Any], files: dict[str, str | None], missing: list[str]
) -> None:
    """A setup that the web wizard holds back lists its open fields."""
    setup = load_run_setup(_state(**parts), lambda _repo: lambda path: files.get(path, ""))
    assert (setup.missing, setup.unsupported) == (missing, [])


def test_the_repositorys_metric_fills_an_empty_one_without_a_contract() -> None:
    """A repository with only a metric.py gives the metric that the open wizard loads."""
    files = {"metric.py": "def score(repo_path):\n    return llm('a')\n"}
    setup = load_run_setup(_state(workspace={"metricCode": " "}), lambda _repo: lambda path: files.get(path, ""))
    assert (setup.missing, setup.unsupported, setup.metric_source) == ([], [], "repository")
    assert setup.state["workspace"]["metricCode"] == "from openascent import llm\n\n" + files["metric.py"]


@pytest.mark.parametrize("choice", ["auto", "gepa"])
def test_an_engine_that_is_not_available_holds_the_run(monkeypatch: pytest.MonkeyPatch, choice: str) -> None:
    """The web slider holds while the catalog says that the engine cannot run here."""
    engines = [SimpleNamespace(id="gepa", available=False)]
    catalog = SimpleNamespace(auto_available=False, engines=engines)
    monkeypatch.setattr(setup_draft_request, "engine_catalog", lambda: catalog)
    setup = load_run_setup(_state(optimizer={"choice": choice}), lambda _repo: lambda _path: "")
    assert setup.missing == ["engine"]


def test_a_secret_of_the_repositorys_own_contract_is_not_supported() -> None:
    """The browser sends saved secrets only for a draft contract, so such a run cannot pass its setup check."""
    setup = load_run_setup(_state(), lambda _repo: lambda _path: _SERVICES)
    assert setup.unsupported == ["repository_secrets"]


@pytest.mark.parametrize(
    "url",
    [
        "https://maps.example.com\\\\@evil.example.net/",
        "https://maps.example.com:99999/",
        "maps.example.com",
        "https://[::1",
        "https://ma ps.example.com",
    ],
)
def test_a_service_url_with_no_clear_host_gets_no_secret(url: str) -> None:
    """A url that two parsers can read as two hosts sends no secret."""
    assert service_secret_hosts(f'[services.maps]\nurl = "{url}"\nkey = "${{MAPS_KEY}}"\n') == {}


def test_the_service_reader_follows_the_browser_line_by_line() -> None:
    """Comments, sub-tables and other tables are read as the browser's scanner reads them."""
    toml = (
        '[services.maps]\r\nurl = "https://Maps.Example.com./x"\r\n[services.maps.headers]\n'
        'url = "https://not-this.example.com"\nA = "${ONE}"\n # ${TWO}\n[run]\nB = "${THREE}"\n'
    )
    assert service_secret_hosts(toml) == {"ONE": "maps.example.com"}


def test_the_metric_helpers_read_odd_code() -> None:
    """An unreadable metric names no model, and an import that exists is not added again."""
    assert declared_metric_model("def score(:", "m") is None
    assert declared_metric_model('llm("a", model="x")\nllm("b")', "y") is None
    assert declared_metric_model('llm("a", model="x")\nllm("b")', "x") == "x"
    present = "from openascent import (\n    llm,\n)\nllm('a')\n"
    assert with_scorer_imports(present) == present
    assert with_scorer_imports("Image('a')\nllm('b')") == "from openascent import llm, Image\n\nImage('a')\nllm('b')"
    assert with_scorer_imports("def llm(x): ...\nllm('a')") == "def llm(x): ...\nllm('a')"


def test_a_draft_of_another_account_or_shape_is_no_setup() -> None:
    """The kept account must be the caller, and the text must be JSON that the database can store."""

    def draft(raw: str) -> dict[str, Any]:
        """Wrap a stored session text."""
        return {"values": {"skynet.wizard.session.v1": raw}}

    assert read_wizard_state(draft('{"account": "alice", "state": {}}'), " Alice ") == {}
    own = '{"account": "alice", "state": {"a": %s}}'
    bad_values = [own % value for value in ("NaN", "1e999", '"\\ud800"', '"\\u0000"')]
    for raw in ('{"account": "bob", "state": {}}', *bad_values, "{", "[]", "[" * 99999):
        assert read_wizard_state(draft(raw), "alice") is None
    assert read_wizard_state(None, "alice") is None


@dataclass
class _Setup:
    """The submit routes over the real submission harness, with a stand-in repository."""

    api: _Harness
    files: dict[str, str | None] = field(default_factory=lambda: {"ascent.toml": _CONTRACT})
    readers: list[str] = field(default_factory=list)

    @property
    def engine(self) -> Engine:
        """The test database."""
        return self.api.store.engine

    def draft(self, chat: Any = "chat-a", owner: Any = "alice", **parts: Any) -> int:
        """Store a draft in a chat, as the setup agent does.

        Args:
            chat: The chat.
            owner: The chat's owner.
            **parts: Changes to the base state.

        Returns:
            The draft's revision.
        """
        raw = json.dumps({"account": owner, "state": _state(**parts)})
        draft = {"left_at": 1, "values": {"skynet.wizard.session.v1": raw}, "chat": {"id": chat}}
        # The storage check opens a second connection, which a locked SQLite file refuses.
        store = SimpleNamespace(
            get_effective_user_storage_quota=lambda _username: 10**12,
            compute_user_storage=lambda _username: StorageUsage(total=0, breakdown={}),
        )
        with Session(self.engine) as session:
            revision = save_chat_setup_draft(session, owner, chat, draft, job_store=store)
            session.commit()
        return revision

    def submit(self, revision: Any, key: Any = "key-1", **body: Any) -> Any:
        """Post a submit.

        Args:
            revision: The reviewed revision.
            key: The ``Idempotency-Key``, or ``None`` for none.
            **body: Changes to the body.

        Returns:
            The response.
        """
        payload = {
            "conversation_id": "chat-a",
            "revision": revision,
            "max_cost_cents": 20,
            "payments": _MANAGED,
            **body,
        }
        assert self.api.client is not None
        return self.api.client.post(_SUBMIT, json=payload, headers={} if key is None else {"Idempotency-Key": key})

    def review(self, chat: str = "chat-a") -> Any:
        """Get a review.

        Args:
            chat: The chat.

        Returns:
            The response.
        """
        assert self.api.client is not None
        return self.api.client.get(_REVIEW, params={"conversation_id": chat})

    def row(self) -> SetupDraftModel:
        """Read the draft row of ``chat-a``."""
        return self.row_of("chat-a", "alice")

    def row_of(self, chat: str, owner: str) -> SetupDraftModel:
        """Read the draft row of a chat.

        Args:
            chat: The chat.
            owner: The chat's owner.

        Returns:
            The row.
        """
        with Session(self.engine) as session:
            row = session.get(SetupDraftModel, (owner, chat))
            assert row is not None
            return row

    def nothing_started(self) -> bool:
        """Tell whether no run and no budget exist."""
        return self.api.count(JobModel) == 0 and self.api.count(ExecutionBudgetModel) == 0


def _open(api: _Harness, monkeypatch: pytest.MonkeyPatch) -> _Setup:
    """Add the draft routes and the test chats to the submission harness.

    Args:
        api: The harness.
        monkeypatch: Replaces the repository host and the price catalog.

    Returns:
        The setup.
    """
    setup = _Setup(api)
    now = datetime.now(UTC)
    with Session(setup.engine) as session:
        for chat, owner in (("chat-a", "alice"), ("chat-2", "alice"), ("bob-chat", "bob")):
            session.add(AgentConversationModel(id=chat, username=owner, title="", created_at=now, updated_at=now))
        session.commit()

    def reader(_engine: Engine, username: str, _repo: Any) -> Callable[[str], str | None]:
        """Read the stand-in repository as one account."""
        setup.readers.append(username)
        return lambda path: setup.files.get(path, "")

    monkeypatch.setattr(setup_draft_request, "_repository_reader", reader)
    monkeypatch.setattr(setup_draft_request, "call_hold_cents", lambda *_args, **_kwargs: Decimal(1))
    assert api.client is not None
    app: Any = api.client.app
    app.include_router(create_setup_draft_router(job_store=api.store))
    app.include_router(create_setup_draft_submit_router(job_store=api.store))
    return setup


@pytest.fixture
def setup(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> _Setup:
    """Give the routes over a SQLite file.

    Args:
        harness: The submission harness.
        monkeypatch: Replaces the repository host.

    Returns:
        The setup.
    """
    return _open(harness, monkeypatch)


@pytest.fixture(params=["sqlite", "postgresql"])
def any_database(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Setup]:
    """Give the routes over SQLite and, when a disposable one is named, over PostgreSQL row locks.

    Args:
        request: Names the database and builds the harness after the store is replaced.
        monkeypatch: Replaces the harness's store.

    Yields:
        The setup.
    """
    if request.param == "sqlite":
        yield _open(request.getfixturevalue("harness"), monkeypatch)
        return
    if not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"):
        pytest.skip("Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.")
    schema = f"setup_submit_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, pool_size=30, connect_args={"options": f"-csearch_path={schema}"})

    def connect(store: Any, _path: Path) -> None:
        """Open the store on the test schema."""
        store._engine = engine
        # The embedding tables need the pgvector extension, and no submit reads them.
        tables = [table for table in Base.metadata.sorted_tables if "embedding" not in table.name]
        Base.metadata.create_all(engine, tables=tables)
        store._session_factory = sessionmaker(bind=engine)

    monkeypatch.setattr(test_protected_submissions._SQLiteJobStore, "__init__", connect)
    try:
        yield _open(request.getfixturevalue("harness"), monkeypatch)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_a_reviewed_setup_starts_one_run_and_its_draft_is_deleted(setup: _Setup) -> None:
    """The run belongs to the caller and its chat, and the draft is gone as after a web submit."""
    revision = setup.draft(meta={"name": "Faster build"})
    review = setup.review()
    assert review.status_code == 200, review.text
    assert (review.json()["revision"], review.json()["ready"]) == (revision, True)

    response = setup.submit(revision)

    assert response.status_code == 201, response.text
    run = response.json()
    assert (run["username"], run["name"]) == ("alice", "Faster build")
    with Session(setup.engine) as session:
        job = session.scalars(select(JobModel)).one()
        assert (job.optimization_id, job.username, job.conversation_id) == (run["optimization_id"], "alice", "chat-a")
        assert job.payload is not None
        assert job.payload["max_cost_cents"] == 20
    row = setup.row()
    assert (row.deleted, row.draft_values, row.chat, row.lock_client_id) == (True, {}, None, None)
    assert row.revision == row.deleted_revision == revision + 1
    assert setup.review().json()["detail"]
    assert setup.review().status_code == 404


def test_a_repeat_returns_the_first_run_after_the_draft_and_the_chat_are_gone(setup: _Setup) -> None:
    """The replay reads neither the deleted draft nor the chat, and spends nothing."""
    revision = setup.draft()
    first = setup.submit(revision).json()

    assert setup.submit(revision).json()["optimization_id"] == first["optimization_id"]
    with Session(setup.engine) as session:
        chat = session.get(AgentConversationModel, "chat-a")
        assert chat is not None
        session.delete(chat)
        session.commit()
    again = setup.submit(revision, key=" key-1 ")
    assert (again.status_code, again.json()["optimization_id"]) == (201, first["optimization_id"])
    assert (setup.api.count(JobModel), len(setup.api.calls)) == (1, 1)


def test_a_replay_keeps_a_newer_draft_and_finishes_a_delete_that_failed(
    setup: _Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed delete does not hide the run; the repeat deletes that draft, and never a later one."""
    revision = setup.draft()

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Lose the database at the end of the submit."""
        raise RuntimeError("database gone")

    with monkeypatch.context() as patch:
        patch.setattr(setup_draft_request, "finish_setup_submit", fail)
        first = setup.submit(revision)
    assert first.status_code == 201, first.text
    assert setup.row().deleted is False

    assert setup.submit(revision).json()["optimization_id"] == first.json()["optimization_id"]
    assert setup.row().deleted is True

    newer = setup.draft()
    assert setup.submit(revision).json()["optimization_id"] == first.json()["optimization_id"]
    assert (setup.row().deleted, setup.row().revision) == (False, newer)


def test_ten_submits_at_once_with_one_key_make_one_run_and_one_hold(any_database: _Setup) -> None:
    """Each other submit gets the first run or a clear "try again", and a retry gets the run."""
    setup = any_database
    revision = setup.draft()
    barrier = threading.Barrier(10)

    def submit(_index: int) -> Any:
        """Post at the same moment as the others."""
        barrier.wait(timeout=10)
        return setup.submit(revision)

    with ThreadPoolExecutor(10) as pool:
        responses = list(pool.map(submit, range(10)))

    runs = {response.json()["optimization_id"] for response in responses if response.status_code == 201}
    refused = {response.json()["detail"] for response in responses if response.status_code != 201}
    assert len(runs) == 1, [response.text for response in responses]
    assert all(response.status_code in (201, 409) for response in responses)
    assert refused <= {ENGLISH_MESSAGES["wizard.setup_draft.submitting"]}
    assert setup.submit(revision).json()["optimization_id"] in runs
    assert (setup.api.count(JobModel), setup.api.count(ExecutionBudgetModel), len(setup.api.calls)) == (1, 1, 1)


def test_submits_at_once_with_their_own_keys_make_one_run(any_database: _Setup) -> None:
    """One reviewed draft makes one run, also from two devices."""
    setup = any_database
    revision = setup.draft()
    barrier = threading.Barrier(6)

    def submit(index: int) -> int:
        """Post with an own key at the same moment as the others."""
        barrier.wait(timeout=10)
        return setup.submit(revision, key=f"key-{index}").status_code

    with ThreadPoolExecutor(6) as pool:
        statuses = sorted(pool.map(submit, range(6)))

    assert statuses == [201, 409, 409, 409, 409, 409]
    assert setup.api.count(JobModel) == 1


def test_nobody_takes_the_setup_while_its_run_starts(any_database: _Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    """During the submit no page saves or takes over, no agent holds the lease, and an agent's draft stays."""
    setup = any_database
    revision = setup.draft()
    seen: dict[str, Any] = {}
    real = setup_draft_request.submit_repo_payload

    def slow(payload: Any, **kwargs: Any) -> Any:
        """Act as the other clients while the run starts."""
        client = setup.api.client
        assert client is not None
        lock = {"conversation_id": "chat-a", "writer": "page-b", "take_over": True}
        seen["lock"] = client.post(f"{_DRAFT}/lock", json=lock).json()["held"]
        params = {"conversation_id": "chat-a", "base_revision": revision, "writer": "page-b"}
        body = {"left_at": 2, "values": {}}
        seen["save"] = client.put(_DRAFT, params=params, json=body).status_code
        seen["other"] = setup.submit(revision, key="key-2").json()["detail"]
        hold_agent_setup_lock(setup.engine, "chat-a", 30)
        seen["holder"] = setup.row().lock_client_id
        seen["agent"] = setup.draft(meta={"name": "Next"})
        return real(payload, **kwargs)

    monkeypatch.setattr(setup_draft_request, "submit_repo_payload", slow)
    response = setup.submit(revision)

    assert response.status_code == 201, response.text
    assert (seen["lock"], seen["save"]) == (False, 409)
    assert seen["other"] == ENGLISH_MESSAGES["wizard.setup_draft.submitting"]
    assert seen["holder"].startswith("submit:")
    # The run holds the reviewed revision. The later draft is another setup, so it stays.
    row = setup.row()
    assert (row.deleted, row.revision, row.lock_client_id) == (False, seen["agent"], None)
    assert response.json()["name"] != "Next"


def test_an_old_revision_is_refused_and_starts_nothing(setup: _Setup) -> None:
    """The person must review a changed setup again."""
    old = setup.draft()
    new = setup.draft(meta={"name": "Changed"})
    for revision in (old, new + 1):
        response = setup.submit(revision)
        assert (response.status_code, response.json()["detail"]) == (
            409,
            ENGLISH_MESSAGES["wizard.setup_draft.changed"],
        )
    assert setup.nothing_started()
    assert setup.row().lock_client_id is None
    assert setup.submit(new).status_code == 201


@pytest.mark.parametrize(
    ("parts", "detail"),
    [
        ({"task": {"objective": ""}}, "task_objective"),
        ({"optimizer": {"reflectionModel": None}}, "reflection_model_config"),
        ({"optimizer": {"choice": "shinka_evolve"}}, "engine"),
        ({"task": {"futureField": True}}, "task.futureField"),
        ({"task": {"repo": {**_REPO, "commit": "main"}}}, "commit"),
        ({"optimizer": {"budget": {"max_iterations": 3}}}, "iteration limit"),
    ],
)
def test_a_setup_that_cannot_run_is_refused_whole(setup: _Setup, parts: dict[str, Any], detail: str) -> None:
    """A missing, unsupported or invalid part names itself, starts nothing and frees the draft."""
    revision = setup.draft(**parts)
    response = setup.submit(revision)
    assert response.status_code == 422, response.text
    assert detail in response.json()["detail"]
    assert setup.nothing_started()
    row = setup.row()
    assert (row.deleted, row.revision, row.lock_client_id) == (False, revision, None)


def test_another_persons_draft_is_not_found(setup: _Setup) -> None:
    """Bob can neither review nor submit Alice's draft, and her key finds him no run."""
    revision = setup.draft()
    setup.api.username = "bob"
    assert setup.review().status_code == 404
    assert setup.submit(revision).status_code == 404
    setup.api.username, setup.api.role = "root", "admin"
    assert setup.submit(revision).status_code == 404
    assert setup.nothing_started()
    setup.api.username, setup.api.role = "alice", "user"
    assert setup.submit(revision).status_code == 201
    setup.api.username = "bob"
    assert setup.submit(revision).status_code == 404


def test_a_low_balance_gives_the_present_error_and_starts_nothing(setup: _Setup) -> None:
    """The refusal is that of the web submit, and the setup stays for a later submit with the same key."""
    revision = setup.draft()
    test_protected_submissions._set_balance(setup.api, 0)
    response = setup.submit(revision)
    assert (response.status_code, response.json()["detail"]) == (
        402,
        ENGLISH_MESSAGES["billing.insufficient_funds"],
    )
    assert setup.nothing_started()
    assert setup.review().json()["models"][0]["choices"] == []
    test_protected_submissions._set_balance(setup.api, 100)
    assert setup.submit(revision).status_code == 201


def _save_key(setup: _Setup, username: str, provider: str = "openrouter", status: str = "verified") -> None:
    """Save a provider key.

    Args:
        setup: The routes.
        username: The key's owner.
        provider: The key's provider.
        status: The key's check result.
    """
    vault_key = submissions.settings.byok_vault_key
    assert vault_key is not None
    cipher = Fernet(vault_key.get_secret_value())
    with Session(setup.engine) as session:
        session.add(
            BillingProviderKeyModel(
                username=username,
                provider=provider,
                secret_ciphertext=cipher.encrypt(b"fixture-key"),
                last4="-key",
                status=status,
            )
        )
        session.commit()


_ROUTED = {"optimizer": {"reflectionModel": {"name": "openrouter/anthropic/claude-sonnet-4.6"}}}


def test_a_key_payment_gives_the_same_run_as_the_web(setup: _Setup) -> None:
    """The stored run of a key payment equals that of the same browser request."""
    _save_key(setup, "alice")
    revision = setup.draft(**_ROUTED)
    review = setup.review().json()
    assert review["models"][0]["choices"] == [
        {"token_source": "managed", "byok_provider": None},
        {"token_source": "byok", "byok_provider": "openrouter"},
    ]
    assert setup.submit(revision, payments=_KEY).status_code == 201

    browser = copy.deepcopy(_CASE["a key payment"]["request"])
    browser["reflection_model_config"] = {
        "name": "openrouter/anthropic/claude-sonnet-4.6",
        "token_source": "byok",
        "byok_provider": "openrouter",
    }
    browser["max_cost_cents"] = 20
    assert setup.api.client is not None
    web = setup.api.client.post("/blackbox/run", json=browser, headers={"Idempotency-Key": "web"})
    assert web.status_code == 201, web.text

    with Session(setup.engine) as session:
        payloads = [job.payload or {} for job in session.scalars(select(JobModel))]
    changing = {"seed"} | {name for name in payloads[0] if name.startswith(("execution_budget", "preflight"))}
    phone, desktop = ({name: value for name, value in item.items() if name not in changing} for item in payloads)
    assert phone == desktop
    assert phone["token_source"] == "byok"


@pytest.mark.parametrize("status", [None, "unverified"])
def test_a_key_that_fails_is_refused_and_never_becomes_credit(setup: _Setup, status: str | None) -> None:
    """Another person's key, and an own key that does not work, stop the run with a funded wallet."""
    _save_key(setup, "bob")
    if status:
        _save_key(setup, "alice", status=status)
    revision = setup.draft(**_ROUTED)
    assert [choice["token_source"] for choice in setup.review().json()["models"][0]["choices"]] == ["managed"]
    response = setup.submit(revision, payments=_KEY)
    assert response.status_code == 400, response.text
    assert "openrouter" in response.json()["detail"]
    assert setup.nothing_started()


@pytest.mark.parametrize(
    "payments",
    [
        [],
        [*_MANAGED, *_MANAGED],
        [*_MANAGED, {"role": "metric_model", "token_source": "managed"}],
        [{"role": "metric_model", "token_source": "managed"}],
        [{"role": "reflection_model", "token_source": "byok"}],
        [{"role": "reflection_model", "token_source": "byok", "byok_provider": " "}],
        [{"role": "reflection_model", "token_source": "managed", "byok_provider": "openai"}],
    ],
)
def test_each_model_needs_one_clear_payment(setup: _Setup, payments: list[dict[str, Any]]) -> None:
    """A missing, doubled, extra or unclear payment never falls back to credit."""
    revision = setup.draft()
    assert setup.submit(revision, payments=payments).status_code == 422
    assert setup.nothing_started()


def test_the_metric_model_has_its_own_payment(setup: _Setup) -> None:
    """The review lists a stored metric model, and names one that follows the reflection model."""
    case = _CASE["a stored metric model with its own payment"]
    revision = setup.draft(**case["state"])
    review = setup.review().json()
    assert [model["role"] for model in review["models"]] == ["reflection_model", "metric_model"]
    assert setup.submit(revision).status_code == 422
    setup.draft(**_CASE["a metric that names its own model"]["state"])
    review = setup.review().json()
    assert [model["role"] for model in review["models"]] == ["reflection_model"]
    assert review["metric"]["model"] == "openai/gpt-judge"


def test_saved_secrets_are_owned_needed_and_approved(setup: _Setup) -> None:
    """The review names the needed secret; the submit takes only the caller's own approved one."""
    store = SavedSecretStore(setup.engine)
    revision = setup.draft(workspace={"files": {"ascent.toml": _SERVICES}})
    needed = {"name": "MAPS_KEY", "host": "maps.example.com", "saved_secret_id": None, "issue": "not_saved"}
    assert setup.review().json()["secrets"] == [needed]
    theirs = store.save("bob", "MAPS_KEY", "fixture-value", ["maps.example.com"])
    assert setup.review().json()["secrets"] == [needed]
    assert setup.submit(revision, saved_secret_ids=[theirs.id]).status_code == 404

    mine = store.save("alice", "MAPS_KEY", "fixture-value", ["other.example.com"])
    assert setup.review().json()["secrets"][0]["issue"] == "host_not_approved"
    assert setup.submit(revision, saved_secret_ids=[mine.id]).status_code == 422
    network = store.save("alice", "NET_KEY", "fixture-value", ["maps.example.com"], "X-Key")
    assert setup.submit(revision, saved_secret_ids=[network.id]).status_code == 409

    store.save("alice", "MAPS_KEY", "fixture-value", ["maps.example.com"])
    review = setup.review()
    assert review.json()["secrets"] == [{**needed, "saved_secret_id": mine.id, "issue": None}]
    assert "fixture-value" not in review.text
    refused = setup.submit(revision)
    assert (refused.status_code, "MAPS_KEY" in refused.json()["detail"]) == (422, True)
    assert setup.nothing_started()
    assert setup.submit(revision, saved_secret_ids=[mine.id]).status_code == 201


def test_a_key_with_other_choices_starts_no_second_run(setup: _Setup) -> None:
    """A used key with another limit is refused, and a failed try does not fix the first limit."""
    revision = setup.draft()
    setup.api.result_status = "failed"
    assert setup.submit(revision, max_cost_cents=30).status_code == 409
    setup.api.result_status = "succeeded"
    assert setup.submit(revision, max_cost_cents=20).status_code == 201
    with Session(setup.engine) as session:
        assert (session.scalars(select(JobModel)).one().payload or {})["max_cost_cents"] == 20
    newer = setup.draft()
    for body in ({"revision": revision, "max_cost_cents": 21}, {"revision": newer}):
        response = setup.submit(**body)
        assert (response.status_code, response.json()["detail"]) == (
            409,
            ENGLISH_MESSAGES["wizard.setup_draft.key_reused"],
        )
    # The same key in another chat is another submit.
    other = setup.draft("chat-2")
    assert setup.submit(other, conversation_id="chat-2").status_code == 201
    assert setup.api.count(JobModel) == 2


@pytest.mark.parametrize("extra", [{"username": "bob"}, {"target": {}}, {"max_cost_cents": 0}, {"revision": 0}])
def test_the_body_takes_no_user_name_and_no_other_field(setup: _Setup, extra: dict[str, Any]) -> None:
    """The user comes from the session, and an unknown field is refused, not ignored."""
    revision = setup.draft()
    assert setup.submit(**{"revision": revision, **extra}).status_code == 422
    assert setup.nothing_started()


@pytest.mark.parametrize("key", [None, "", "  ", "k" * 129])
def test_a_submit_needs_a_usable_key(setup: _Setup, key: str | None) -> None:
    """Without a key a retry could start a second run."""
    assert setup.submit(setup.draft(), key=key).status_code == 422
    assert setup.nothing_started()


def test_another_clients_lease_blocks_a_submit(setup: _Setup) -> None:
    """A page or an agent turn that edits the setup keeps it; the lease holder can submit."""
    revision = setup.draft()
    assert setup.api.client is not None
    lock = {"conversation_id": "chat-a", "writer": "phone-1"}
    assert setup.api.client.post(f"{_DRAFT}/lock", json=lock).json()["held"] is True
    for writer in (None, "page-b"):
        response = setup.submit(revision, writer=writer)
        assert (response.status_code, response.json()["detail"]) == (
            409,
            ENGLISH_MESSAGES["wizard.setup_draft.locked"],
        )
    assert setup.submit(revision, writer=AGENT_CLIENT_ID).status_code == 422
    assert setup.submit(revision, writer="phone-1").status_code == 201


def test_a_dead_submit_frees_the_setup_when_its_lease_ends(setup: _Setup) -> None:
    """A renewal extends the lease, and a crash leaves the setup locked only until the lease ends."""
    revision = setup.draft()
    claim = {"revision": revision, "writer": None, "client_id": "submit:dead"}
    claim_setup_submit(setup.engine, "alice", "chat-a", **claim)
    with Session(setup.engine) as session:
        row = session.get(SetupDraftModel, ("alice", "chat-a"))
        assert row is not None
        row.lock_expires_at = datetime.now(UTC) + timedelta(seconds=1)
        session.commit()
    renew_setup_submit(setup.engine, "alice", "chat-a", "submit:other")
    renew_setup_submit(setup.engine, "alice", "chat-a", "submit:dead")
    expires = setup.row().lock_expires_at
    assert expires is not None
    assert expires.replace(tzinfo=UTC) > datetime.now(UTC) + timedelta(seconds=30)
    assert setup.submit(revision).status_code == 409
    with Session(setup.engine) as session:
        row = session.get(SetupDraftModel, ("alice", "chat-a"))
        assert row is not None
        row.lock_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    assert setup.submit(revision).status_code == 201


def test_the_review_shows_what_the_browser_adds(setup: _Setup) -> None:
    """The repository's metric command, the inputs, the engine and the files are in the review, without rows."""
    setup.files = {"ascent.toml": _CONTRACT + '[metric]\nfiles = ["eval"]\nentry = ["python", "eval/score.py"]\n'}
    case = _CASE["inline pairs with a split that needs scaling"]
    setup.draft(
        **{
            **case["state"],
            "workspace": {"metricCode": "", "files": {"src/a.py": "A = 1"}},
            "optimizer": {"choice": "gepa", "maxCostCents": 700},
        }
    )
    review = setup.review().json()
    assert review["goal"] == "Make the build faster."
    assert (review["repository"], review["repo_provider"], review["branch"]) == ("example/site", "github", "")
    assert (review["editable_paths"], review["changed_files"]) == (["."], ["src/a.py"])
    assert review["metric"] == {
        "kind": "command",
        "source": "repository",
        "text": None,
        "command": ["python", "eval/score.py"],
        "model": None,
    }
    assert (review["inputs"]["source"], review["inputs"]["rows"]) == ("inline", 2)
    assert (review["engine"], review["max_cost_cents"], review["sandbox_provider"]) == ("gepa", 700, "vercel")
    assert (review["missing"], review["unsupported"], review["ready"]) == ([], [], True)
    assert setup.readers == ["alice"]


@pytest.mark.parametrize("code", ["connectors.not_found", "connectors.rejected"])
def test_a_repository_that_the_host_refuses_stops_the_submit(
    setup: _Setup, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """The review still loads with the host's code, and the submit gives the host's refusal."""

    def refuse(*_args: Any) -> None:
        """Answer that Skynet may not read the repository."""
        raise DomainError(code, status=409, provider="GitHub")

    monkeypatch.setattr(setup_draft_request, "_repository_reader", refuse)
    revision = setup.draft()
    review = setup.review().json()
    assert (review["repository_error"], review["ready"], review["missing"]) == (code, False, [])
    response = setup.submit(revision)
    assert (response.status_code, setup.nothing_started()) == (409, True)


@pytest.mark.parametrize("where", ["link", "file"])
def test_a_host_that_does_not_answer_holds_only_a_run_with_no_metric(
    setup: _Setup, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """As in the web, a run with its own metric goes to the setup check, and an empty metric stops with the cause."""
    error = DomainError("connectors.expired", status=409, provider="GitHub")

    def fail(*_args: Any) -> str:
        """Answer as an expired connection does."""
        raise error

    monkeypatch.setattr(setup_draft_request, "_repository_reader", fail if where == "link" else lambda *_args: fail)
    empty = setup.draft(workspace={"metricCode": ""})
    review = setup.review().json()
    assert (review["repository_error"], review["ready"], review["missing"]) == (
        "connectors.expired",
        False,
        ["metric_code"],
    )
    refused = setup.submit(empty)
    assert (refused.status_code, refused.json()["detail"]) == (409, error.detail)
    assert setup.nothing_started()

    revision = setup.draft()
    review = setup.review().json()
    assert (review["repository_error"], review["ready"]) == ("connectors.expired", True)
    assert setup.submit(revision).status_code == 201


def _host(monkeypatch: pytest.MonkeyPatch, *, secret: Any, branches: Exception | None = None) -> list[tuple[Any, ...]]:
    """Replace the repository host and the caller's connection.

    Args:
        monkeypatch: Replaces them.
        secret: The connection, or the error of its read.
        branches: The host's error for the repository check.

    Returns:
        The calls that reach the host.
    """
    calls: list[tuple[Any, ...]] = []

    def connection(*_args: Any) -> Any:
        """Answer as the vault does."""
        if isinstance(secret, Exception):
            raise secret
        return secret

    def list_branches(*args: Any) -> dict[str, Any]:
        """Record the repository check."""
        calls.append(("branches", *args))
        if branches is not None:
            raise branches
        return {}

    def read_repo_file(*args: Any) -> dict[str, Any]:
        """Record the read and answer by path."""
        calls.append(("file", *args[:4]))
        return {"missing": args[3] == "gone", "text": None if args[3] == "binary" else "text"}

    host = SimpleNamespace(list_branches=list_branches, read_repo_file=read_repo_file)
    monkeypatch.setattr(setup_draft_request.repo_hosts, "host", lambda _name: host)
    monkeypatch.setattr(setup_draft_request, "ConnectorVault", lambda _engine: None)
    monkeypatch.setattr(setup_draft_request, "connector_secret", connection)
    return calls


_NOT_LINKED = DomainError("connectors.not_connected", status=409, provider="GitHub")


def test_the_repository_reader_uses_only_the_callers_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unlinked account reads anonymously, and any other connection problem is reported."""
    engine = create_engine("sqlite://")
    repo = {"repository": "example/site", "branch": "dev"}
    calls = _host(monkeypatch, secret=_NOT_LINKED)
    read = setup_draft_request._repository_reader(engine, "alice", repo)
    assert [read(path) for path in ("a", "gone", "binary")] == ["text", "", None]
    assert calls[:2] == [("branches", None, "example/site"), ("file", None, "example/site", "dev", "a")]
    _host(monkeypatch, secret=DomainError("connectors.expired", status=409, provider="GitHub"))
    with pytest.raises(DomainError) as caught:
        setup_draft_request._repository_reader(engine, "alice", repo)
    assert caught.value.code == "connectors.expired"


def test_the_repository_check_refuses_only_on_a_clear_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing repository is refused; a rate limit is not, and GitLab needs its connection for the check."""
    engine = create_engine("sqlite://")
    repo = {"repository": "example/site"}
    linked = SimpleNamespace(access_token="fixture")
    _host(monkeypatch, secret=linked, branches=DomainError("connectors.not_found", status=404, provider="GitHub"))
    with pytest.raises(DomainError) as caught:
        setup_draft_request._repository_reader(engine, "alice", repo)
    assert caught.value.code == "connectors.not_found"
    for unclear in (
        DomainError("connectors.rate_limited", status=429, provider="GitHub"),
        SecondaryLimitError("connectors.rejected", status=409, provider="GitHub"),
    ):
        _host(monkeypatch, secret=linked, branches=unclear)
        assert setup_draft_request._repository_reader(engine, "alice", repo)("a") == "text"
    gitlab = {**repo, "provider": "gitlab"}
    calls = _host(monkeypatch, secret=linked)
    setup_draft_request._repository_reader(engine, "alice", gitlab)
    assert calls == [("branches", linked, "example/site")]
    calls = _host(monkeypatch, secret=_NOT_LINKED)
    setup_draft_request._repository_reader(engine, "alice", gitlab)
    assert calls == []


def test_the_draft_load_and_run_count_stay_consistent(setup: _Setup) -> None:
    """A claim gives the draft that it checked, and changes no revision."""
    revision = setup.draft()
    draft = claim_setup_submit(setup.engine, "alice", "chat-a", revision=revision, writer=None, client_id="submit:test")
    with Session(setup.engine) as session:
        assert load_chat_setup_draft(session, "alice", "chat-a") == draft
        assert session.scalar(select(func.count()).select_from(JobModel)) == 0
