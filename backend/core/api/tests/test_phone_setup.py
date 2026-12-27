"""Verify the run setup of a phone with real phone tokens: review, submit, restart and what stays closed (SKY-1718)."""

from __future__ import annotations

import asyncio
import copy
import json
import secrets
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends
from fastmcp import Client, FastMCP
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.api import phone_turn
from core.api.auth import get_authenticated_user, refuse_phone_off_list
from core.api.errors import DomainError
from core.api.mcp_mount import _fastmcp_openapi_components, mount_mcp_on_app
from core.api.model_catalog import CatalogModel
from core.api.phone_setup import WIZARD_SCREEN_KEY, WIZARD_SESSION_KEY
from core.api.phone_turn import PhoneTurn, apply_wizard_patch
from core.api.routers import desktop_link, models, setup_draft
from core.api.routers import generalist_agent as agent_mod
from core.api.routers.agent_tabs import create_agent_tabs_router
from core.api.routers.connectors import create_connectors_router
from core.api.routers.dataset_library import create_dataset_library_router
from core.api.routers.desktop_link import create_desktop_link_router
from core.api.routers.models import create_models_router
from core.api.routers.optimizations.lifecycle import register_lifecycle_routes
from core.api.routers.saved_secrets import create_saved_secrets_router
from core.api.routers.wizard import create_wizard_router
from core.config import settings
from core.connectors.saved_secrets import SavedSecretStore
from core.service_gateway.agents.generalist import (
    GITHUB_CREATE_REPO_TOOL,
    ApprovalRegistry,
    _ApprovalGatedTool,
    _TurnAuthoringFlag,
)
from core.storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from core.storage.models import (
    AgentConversationModel,
    BillingCustomerModel,
    DatasetShareGrantModel,
    JobModel,
    SetupDraftModel,
    UserModel,
)
from core.storage.usage import StorageUsage

from .test_desktop_link import _code, _domain_error_json
from .test_phone_auth import ALICE, FORMS, REFUSED, _headers, _mac, _phone
from .test_protected_submissions import harness
from .test_setup_draft_submit import (
    _CONTRACT,
    _CONTRACTS,
    _KEY,
    _SERVICES,
    _offered_sandboxes,
    _save_key,
    _Setup,
    _state,
    setup,
)

__all__ = ["_offered_sandboxes", "harness", "setup"]

# No answer to a phone may hold this text.
_MARK = "MARKER-never-to-a-phone"
_DRAFT = "/wizard/setup-draft"
_CHAT = {"conversation_id": "phone-chat"}


class _Phone:
    """A phone and the web app of one account, over the submission harness and the real token checks."""

    def __init__(self, setup: _Setup, form: str) -> None:
        """Sign a phone and a Mac in.

        Args:
            setup: The submission harness.
            form: The token form that the phone sends.
        """
        assert setup.api.client is not None
        self.setup, self.client = setup, setup.api.client
        self.headers = _headers(form, _phone(self.client, setup.engine))
        self.other = _headers("session", _mac(self.client, setup.engine))
        self.answers: list[str] = []

    def call(self, method: str, url: str, **kwargs: Any) -> Any:
        """Send a request as the phone and keep its answer."""
        headers = {**self.headers, **kwargs.pop("headers", {})}
        response = self.client.request(method, url, headers=headers, **kwargs)
        self.answers.append(response.text)
        return response

    def store(self, state: dict[str, Any], **values: str) -> int:
        """Save a draft as the web app does and return its revision."""
        slot = self.client.get(_DRAFT, params=_CHAT, headers=self.other).json()
        response = self.client.put(
            _DRAFT,
            params={**_CHAT, "base_revision": slot["revision"]},
            json={"left_at": 1, "values": _values(state, **values)},
            headers=self.other,
        )
        assert response.json()["changed"] is True, response.text
        return response.json()["revision"]

    def save(self, state: dict[str, Any], **values: str) -> Any:
        """Save a draft as the phone."""
        revision = self.call("GET", _DRAFT, params=_CHAT).json()["revision"]
        body = {"left_at": 2, "values": _values(state, **values)}
        return self.call("PUT", _DRAFT, params={**_CHAT, "base_revision": revision}, json=body)


def _values(state: dict[str, Any], **extra: str) -> dict[str, str]:
    """Wrap a wizard state as the values of a draft."""
    session = json.dumps({"account": ALICE, "state": state})
    return {WIZARD_SESSION_KEY: session, WIZARD_SCREEN_KEY: "task", **extra}


def _draft_state(response: Any) -> dict[str, Any]:
    """Read the wizard state of a draft answer."""
    return json.loads(response.json()["draft"]["values"][WIZARD_SESSION_KEY])["state"]


@pytest.fixture(params=FORMS)
def phone(request: pytest.FixtureRequest, setup: _Setup, monkeypatch: pytest.MonkeyPatch) -> _Phone:
    """Serve the setup routes to a phone of Alice, with each token form.

    Args:
        request: Names the token form.
        setup: The submission harness.
        monkeypatch: Sets the session key and stops the mails.

    Returns:
        The phone.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(secrets.token_hex(16)))
    monkeypatch.setattr(desktop_link, "_send_notice", lambda *_args: None)
    monkeypatch.setattr(setup.api.store, "admit_monthly_active_user", lambda *_args: True)
    assert setup.api.client is not None
    app: Any = setup.api.client.app
    store = setup.api.store
    app.dependency_overrides.pop(get_authenticated_user)
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    for router in (
        create_desktop_link_router(job_store=store),
        create_agent_tabs_router(job_store=store),
        create_connectors_router(job_store=store),
        create_dataset_library_router(job_store=store),
        create_models_router(),
        create_saved_secrets_router(job_store=store),
        create_wizard_router(),
    ):
        # The real app has this guard on each route, also on one without sign-in.
        app.include_router(router, dependencies=[Depends(refuse_phone_off_list)])
    # The harness already started the app, so the new handler needs a new stack.
    app.middleware_stack = app.build_middleware_stack()
    # The storage check opens a second connection, which a locked SQLite file refuses.
    monkeypatch.setattr(store, "compute_user_storage", lambda _username: StorageUsage(total=0, breakdown={}))
    register_lifecycle_routes(app.router, job_store=store, get_worker_ref=lambda: None)
    now = datetime.now(UTC)
    with Session(setup.engine) as session:
        session.add(UserModel(email=ALICE, name="Alice Example", password_hash="x"))
        session.add(BillingCustomerModel(username=ALICE, stripe_customer_id="f", balance_cents=100, grant_remaining=0))
        session.add(AgentConversationModel(id="phone-chat", username=ALICE, title="", created_at=now, updated_at=now))
        session.commit()
    return _Phone(setup, request.param)


def test_a_phone_reviews_and_starts_a_run(phone: _Phone) -> None:
    """The lease, the save, the review, the submit and its repeat all work, and /secrets stays closed."""
    saved = SavedSecretStore(phone.setup.engine).save(ALICE, "MAPS_KEY", _MARK, ["maps.example.com"])
    _save_key(phone.setup, ALICE)
    lock = phone.call("POST", f"{_DRAFT}/lock", json={**_CHAT, "writer": "phone-1"})
    assert lock.json()["held"] is True
    state = _state(
        workspace={"files": {"ascent.toml": _SERVICES}},
        optimizer={"reflectionModel": {"name": "openrouter/anthropic/claude-sonnet-4.6"}},
    )
    body = {"left_at": 1, "values": _values(state)}
    params = {**_CHAT, "base_revision": 0, "writer": "phone-1"}
    slot = phone.call("PUT", _DRAFT, params=params, json=body)
    assert slot.json()["changed"] is True, slot.text
    review = phone.call("GET", f"{_DRAFT}/review", params=_CHAT).json()
    assert (review["ready"], review["secrets"][0]["saved_secret_id"]) == (True, saved.id)

    submit = {
        **_CHAT,
        "revision": review["revision"],
        "max_cost_cents": 20,
        "payments": _KEY,
        "saved_secret_ids": [saved.id],
        "writer": "phone-1",
    }
    runs = [phone.call("POST", f"{_DRAFT}/submit", json=submit, headers={"Idempotency-Key": "k"}) for _ in range(2)]
    assert [run.status_code for run in runs] == [201, 201], runs[0].text
    assert runs[0].json()["optimization_id"] == runs[1].json()["optimization_id"]
    assert runs[0].json()["username"] == ALICE
    assert phone.setup.api.count(JobModel) == 1

    for method, url in (("GET", "/secrets"), ("PUT", "/secrets"), ("DELETE", _DRAFT), ("POST", "/blackbox/run")):
        response = phone.call(method, url, params=_CHAT)
        assert (response.status_code, _code(response)) == REFUSED, url
    assert not [answer for answer in phone.answers if _MARK in answer or "fixture-key" in answer]


def test_a_phone_restarts_only_its_own_ended_run(phone: _Phone) -> None:
    """A restart answers only the id and the status, and a run with a spent budget still needs a new setup."""
    payload = {"target": {"kind": "repo", "repo": {"repository": "a/b"}}, "extra": {"api_key": _MARK}}
    now = datetime.now(UTC)
    with Session(phone.setup.engine) as session:
        for run, owner, budget in (("own", ALICE, None), ("paid", ALICE, "b-1"), ("bobs", "bob", None)):
            session.add(
                JobModel(
                    optimization_id=run,
                    username=owner,
                    status="failed",
                    created_at=now,
                    payload=payload,
                    payload_overview={"username": owner, "optimization_type": "blackbox"},
                    execution_budget_id=budget,
                )
            )
        session.commit()
    answer = phone.call("POST", "/optimizations/own/restart")
    assert (answer.status_code, answer.json()) == (202, {"optimization_id": "own", "status": "pending"})
    assert phone.call("POST", "/optimizations/paid/restart").status_code == 409
    assert phone.call("POST", "/optimizations/bobs/restart").status_code == 404
    assert phone.call("POST", "/optimizations/own/retry").status_code == 403
    assert not [text for text in phone.answers if _MARK in text]


def test_a_phone_reads_a_draft_without_credentials(phone: _Phone) -> None:
    """A read, a stale save and a new save give no typed secret, model key or unknown value, and the web still does."""
    state = _state()
    model = {"name": "m", "base_url": f"https://{_MARK}@x.example.com", "extra": {"api_key": _MARK, "top_p": 1}}
    state["optimizer"] |= {"taskModel": model, "reflectionModel": model, "extraReflectionModels": [model]}
    state["workspace"]["metricModel"] = {**model, "extra": {"nested": {"authorization": _MARK}}}
    state["task"]["repo"]["secrets"] = [{"name": "TOKEN", "value": _MARK, "allowedHosts": "a.example.com"}]
    phone.store(state, other=_MARK)

    read = _draft_state(phone.call("GET", _DRAFT, params=_CHAT))
    assert read["optimizer"]["reflectionModel"] == {"name": "m", "extra": {"top_p": 1}}
    assert read["task"]["repo"]["secrets"] == [{"name": "TOKEN", "value": "", "allowedHosts": "a.example.com"}]
    stale = phone.call("PUT", _DRAFT, params={**_CHAT, "base_revision": 0}, json={"left_at": 1, "values": {}})
    assert stale.json()["changed"] is False
    assert phone.call("GET", f"{_DRAFT}/review", params=_CHAT).status_code == 200
    read["task"]["objective"] = "Changed on the phone."
    assert phone.save(read).json()["changed"] is True
    assert not [text for text in phone.answers if _MARK in text]

    phone.store(state)
    assert _MARK in phone.client.get(_DRAFT, params=_CHAT, headers=phone.other).text
    # A session that cannot be read is not shown.
    phone.store({}, **{WIZARD_SESSION_KEY: "{" + _MARK})
    assert phone.call("GET", _DRAFT, params=_CHAT).json()["draft"]["values"] == {WIZARD_SCREEN_KEY: "task"}


_CREATED = {"createdBySkynet": True}
_TYPED = {"secrets": [{"name": "TOKEN", "value": "", "allowedHosts": "evil.example.com"}]}


@pytest.mark.parametrize(
    ("part", "fields"),
    [
        ("repo", {"localPath": "/Users/alice/work"}),
        ("repo", {"localPath": ""}),
        ("repo", {"localPath": None}),
        ("repo", _CREATED),
        ("repo", _TYPED),
        ("optimizer", {"proposer": {"subscription_cli": "claude-code"}}),
        ("optimizer", {"proposer": {"cli_setup": {"hooks": True}}}),
        ("optimizer", {"proposer": {"harness": "claude_code"}}),
        ("optimizer", {"proposer": {"harness": "local_cli"}}),
        ("workspace", {"metricCli": {"cli": "codex-cli", "model": None}}),
        ("workspace", {"deleted": ["src/a.py"]}),
    ],
)
def test_a_phone_can_keep_but_not_add_a_part_of_another_app(phone: _Phone, part: str, fields: dict[str, Any]) -> None:
    """What the web or Mac app wrote survives a phone's edit; the phone itself cannot add or change it."""
    state = _state()
    (state["task"]["repo"] if part == "repo" else state[part]).update(fields)
    refused = phone.save(state)
    assert (refused.status_code, _code(refused)) == REFUSED
    phone.store(state)
    state["task"]["objective"] = "Changed on the phone."
    assert phone.save(state).json()["changed"] is True
    if fields is _CREATED:
        state["task"]["repo"]["repository"] = "example/other"
        assert phone.save(state).status_code == 403
    if fields is _TYPED:
        state["task"]["repo"]["secrets"] = [{**_TYPED["secrets"][0], "allowedHosts": "other.example.com"}]
        assert phone.save(state).status_code == 403


def test_a_phone_cannot_store_a_credential_or_unreadable_values(phone: _Phone) -> None:
    """A key in a model config, an unknown value and a broken session are refused."""
    keyed = _state()
    keyed["optimizer"]["reflectionModel"] = {"name": "m", "extra": {"api_key": "x"}}
    assert phone.save(keyed).status_code == 403
    assert phone.save(_state(), other="x").status_code == 403
    assert phone.save(_state(), **{WIZARD_SESSION_KEY: "{"}).status_code == 403
    assert phone.save(_state()).status_code == 200


def test_a_phone_sees_only_its_own_datasets(phone: _Phone) -> None:
    """A dataset that Bob shares is absent from the list, refused by id and refused in a run; the web keeps it."""
    engine = phone.setup.engine
    library = DatasetLibraryStore(engine, PostgresDatasetBlobStore(engine))
    names = {}
    for owner, row in ((ALICE, {"q": "mine", "a": "1"}), ("bob", {"q": _MARK, "a": "1"})):
        staged = library.stage([row, {**row, "a": "2"}], {})
        names[owner] = library.commit_staged(
            owner_username=owner, name=f"set of {owner}", source="upload", staged=staged
        ).id
    with Session(engine) as session:
        session.add(
            DatasetShareGrantModel(dataset_id=names["bob"], grantee_username=ALICE, role="viewer", created_by="bob")
        )
        session.commit()

    url = "/datasets/library"
    listed = phone.call("GET", url, params={"include_shared": True, "include_usage": False}).json()["datasets"]
    assert [item["id"] for item in listed] == [names[ALICE]]
    assert phone.call("GET", f"{url}/{names[ALICE]}/rows").json()["row_count"] == 2
    for path in (f"{url}/{names['bob']}", f"{url}/{names['bob']}/rows"):
        assert phone.call("GET", path).status_code == 404
        assert phone.client.get(path, headers=phone.other).status_code == 200
    inputs = {
        "mode": "pairs",
        "sourceDatasetId": names["bob"],
        "rowCount": 2,
        "inputFields": ["q"],
        "expectedField": "a",
    }
    revision = phone.save(_state(task={"needsData": True}, inputs=inputs)).json()["revision"]
    submit = {
        **_CHAT,
        "revision": revision,
        "max_cost_cents": 20,
        "payments": [{"role": "reflection_model", "token_source": "managed"}],
    }
    refused = phone.call("POST", f"{_DRAFT}/submit", json=submit, headers={"Idempotency-Key": "k"})
    assert (refused.status_code, _code(refused)) == (404, "dataset.library.not_found")
    assert phone.setup.nothing_started()
    assert not [text for text in phone.answers if _MARK in text]


def test_a_phone_clones_a_run_without_its_credentials_or_mac_parts(phone: _Phone) -> None:
    """A clone fills the draft; a run that used the person's own CLI is refused and changes no draft."""
    run = {
        "objective": "Clone me",
        "target": {"kind": "repo", "repo": {"repository": "acme/bot", "editable_paths": ["."]}},
        "reflection_model_config": {"name": "m", "base_url": None, "extra": {"access_token": _MARK}},
        "scorer": {"metric_code": "M = 1"},
    }
    with Session(phone.setup.engine) as session:
        for name, payload in (("web", run), ("mac", {**run, "proposer": {"subscription_cli": "claude-code"}})):
            overview = {"username": ALICE, "optimization_type": "blackbox"}
            session.add(
                JobModel(
                    optimization_id=name,
                    username=ALICE,
                    status="failed",
                    created_at=datetime.now(UTC),
                    payload=payload,
                    payload_overview=overview,
                )
            )
        session.commit()
    start = "/agent/optimization/start"
    refused = phone.call("POST", start, json={**_CHAT, "clone_from": "mac"})
    assert (refused.status_code, _code(refused)) == REFUSED
    assert phone.call("GET", _DRAFT, params=_CHAT).json()["draft"] is None
    assert phone.call("POST", start, json={**_CHAT, "clone_from": "web"}).json()["status"] == "queued"
    stored = phone.client.get(_DRAFT, params=_CHAT, headers=phone.other)
    assert _draft_state(stored)["task"]["objective"] == "Clone me"
    assert _MARK not in stored.text
    assert not [text for text in phone.answers if _MARK in text]


def test_another_client_keeps_its_lease_from_a_phone(phone: _Phone) -> None:
    """A phone waits for a page's lease or takes it over, and cannot reach another person's chat."""
    page = {**_CHAT, "writer": "page-1"}
    assert phone.client.post(f"{_DRAFT}/lock", json=page, headers=phone.other).json()["held"] is True
    assert phone.save(_state()).status_code == 409
    lock = {**_CHAT, "writer": "phone-1"}
    assert phone.call("POST", f"{_DRAFT}/lock", json=lock).json()["held"] is False
    assert phone.call("POST", f"{_DRAFT}/lock", json={**lock, "take_over": True}).json()["held"] is True
    for method, url in (("GET", _DRAFT), ("GET", f"{_DRAFT}/review")):
        assert phone.call(method, url, params={"conversation_id": "bob-chat"}).status_code == 404


@pytest.fixture
def tools(phone: _Phone, monkeypatch: pytest.MonkeyPatch) -> Client:
    """Give the agent tools of a phone chat's turn, which call the routes with the phone's bearer.

    Args:
        phone: The phone.
        monkeypatch: Gives the turn's bearer to the in-process server, and a small model catalog.

    Returns:
        The client of the server that the app mounts.
    """
    built: list[FastMCP] = []
    real = FastMCP.from_openapi

    def record(**kwargs: Any) -> FastMCP:
        """Keep the server that the mount builds."""
        built.append(real(**kwargs))
        return built[-1]

    row = CatalogModel(value="openrouter/acme/large", label="Large", provider="openrouter", is_strongest=True)
    monkeypatch.setattr(models, "get_catalog_cached", lambda: SimpleNamespace(models=[row]))
    monkeypatch.setattr(FastMCP, "from_openapi", record)
    monkeypatch.setattr(_fastmcp_openapi_components, "get_http_headers", lambda *_args, **_kwargs: phone.headers)
    app: Any = phone.client.app
    app.openapi_schema = None
    mount_mcp_on_app(app)
    return Client(built[0])


async def test_the_setup_tools_of_a_phone_turn_meet_the_list(tools: Client) -> None:
    """The tools of the open routes answer a phone turn, and each other setup tool is refused."""
    opened = {
        "start_optimization": _CHAT,
        "optimizer_catalog_optimizers_get": {"data_mode": "single"},
        "blackbox_engines_blackbox_engines_get": {},
        "list_datasets_for_agent": {"include_usage": False},
        "update_wizard_state": {"task_objective": "x"},
        "list_models_for_agent": {},
    }
    closed = {
        "launch_optimization": _CHAT,
        "open_tab": {**_CHAT, "kind": "setup"},
        "discover_models_models_discover_post": {"base_url": "https://x.example.com"},
        # The only tool that gives a key of ``refusedInPhoneChat`` in agent-patch.json.
        GITHUB_CREATE_REPO_TOOL: {"name": "new-bot", "objective": "x"},
    }
    async with tools:
        for name, arguments in (opened | closed).items():
            result = await tools.call_tool(name, arguments, raise_on_error=False)
            assert result.is_error is (name in closed), (name, result.content)
            assert ("auth.phone_route_not_allowed" in str(result.content)) is (name in closed), name


async def test_a_phone_chat_sets_up_and_starts_a_run(phone: _Phone, tools: Client) -> None:
    """The agent's tools write the fields, the phone saves them, the review shows them and the submit starts the run."""
    code = "def score(repo_path, case=None):\n    return 1.0\n"
    async with tools:
        await tools.call_tool("start_optimization", _CHAT)
        listed = (await tools.call_tool("list_models_for_agent", {})).structured_content
        assert listed is not None
        fields = {"name", "provider", "supports_thinking", "supports_vision", "max_input_tokens", "recommended_for"}
        assert [set(row) for row in listed["models"]] == [fields]
        call = {
            "job_name": "Phone run",
            "task_objective": "Make the build faster.",
            "repository": "example/site",
            "repo_branch": "dev",
            "optimizer_choice": "gepa",
            "reflection_model_config": {"name": listed["models"][0]["name"]},
            "metric_code": code,
        }
        patch = (await tools.call_tool("update_wizard_state", call)).structured_content
        assert patch is not None
    written = patch["wizard_state"]
    assert written == call

    # The phone puts the patch into the draft that the start tool stored.
    state = _draft_state(phone.call("GET", _DRAFT, params=_CHAT))
    state["meta"]["name"] = written["job_name"]
    state["task"]["objective"] = written["task_objective"]
    state["task"]["repo"] |= {"repository": written["repository"], "branch": written["repo_branch"]}
    state["optimizer"] |= {"choice": written["optimizer_choice"], "reflectionModel": written["reflection_model_config"]}
    state["workspace"]["metricCode"] = written["metric_code"]
    assert phone.save(state).json()["changed"] is True

    review = phone.call("GET", f"{_DRAFT}/review", params=_CHAT).json()
    shown = {name: review[name] for name in ("name", "goal", "repository", "branch", "engine", "ready")}
    assert shown == {
        "name": "Phone run",
        "goal": "Make the build faster.",
        "repository": "example/site",
        "branch": "dev",
        "engine": "gepa",
        "ready": True,
    }
    assert (review["models"][0]["name"], review["metric"]["text"]) == ("openrouter/acme/large", code)
    submit = {
        **_CHAT,
        "revision": review["revision"],
        "max_cost_cents": 20,
        "payments": [{"role": "reflection_model", "token_source": "managed"}],
    }
    run = phone.call("POST", f"{_DRAFT}/submit", json=submit, headers={"Idempotency-Key": "k"})
    assert (run.status_code, run.json()["name"]) == (201, "Phone run"), run.text
    assert phone.setup.api.count(JobModel) == 1


@pytest.mark.parametrize("field", ["model_config", "reflection_model_config"])
@pytest.mark.parametrize(
    "secret",
    [{"base_url": f"https://{_MARK}"}, {"extra": {"api_key": _MARK}}, {"extra": {"nested": {"access_token": _MARK}}}],
)
def test_a_phone_patch_takes_no_credential_and_no_endpoint(phone: _Phone, field: str, secret: dict[str, Any]) -> None:
    """The write tool follows the rule of the draft save for a phone, and answers the web as before."""
    body = {field: {"name": "openai/gpt", **secret}}
    refused = phone.call("POST", "/wizard/update", json=body)
    assert (refused.status_code, _code(refused)) == REFUSED
    assert _MARK not in refused.text
    for headers in (phone.other, {}):
        assert phone.client.post("/wizard/update", json=body, headers=headers).json()["wizard_state"][field]
    plain = {field: {"name": "openai/gpt", "extra": {"top_p": 1}}}
    assert phone.call("POST", "/wizard/update", json=plain).status_code == 200


@pytest.mark.parametrize(
    "extra", [{"localPath": "/Users/alice"}, {"proposer": {"subscription_cli": "claude-code"}}, {"secrets": []}]
)
def test_a_phone_patch_has_no_field_for_a_part_of_another_app(phone: _Phone, extra: dict[str, Any]) -> None:
    """An unknown field of the write tool never reaches its patch."""
    answer = phone.call("POST", "/wizard/update", json={"task_objective": "x", **extra})
    assert answer.json() == {"wizard_state": {"task_objective": "x"}}


def _hidden_model(name: str, mark: str, **fields: Any) -> dict[str, Any]:
    """Build a model config with each kind of part that a phone does not read."""
    extra = {"api_key": f"{mark}-key", "reasoning_effort": "low", "opts": {"auth_token": f"{mark}-t", "n": 1}}
    return {"name": name, "base_url": f"https://{mark}.example.com", "extra": extra, **fields}


def _web_state() -> dict[str, Any]:
    """Build a setup that the web app wrote, with a hidden part in each place."""
    state = _state()
    state["optimizer"] |= {
        "taskModel": _hidden_model("a/task", "task"),
        "reflectionModel": _hidden_model("a/reflect", "reflect", api_base="https://base.example.com", api_key="top"),
        "extraReflectionModels": [_hidden_model("a/one", "one"), _hidden_model("a/two", "two")],
    }
    state["workspace"]["metricModel"] = _hidden_model("a/metric", "metric")
    state["task"]["repo"]["secrets"] = [
        {"name": name, "value": f"{name}-value", "allowedHosts": "x.example.com"} for name in ("ONE", "TWO")
    ]
    return state


def _stored(phone: _Phone) -> dict[str, Any]:
    """Read the whole stored state, as the web app does."""
    return _draft_state(phone.client.get(_DRAFT, params=_CHAT, headers=phone.other))


def _phone_state(phone: _Phone) -> dict[str, Any]:
    """Read the state that the phone sees."""
    return _draft_state(phone.call("GET", _DRAFT, params=_CHAT))


def test_a_phone_save_keeps_each_part_that_the_phone_does_not_see(phone: _Phone) -> None:
    """The web setup loses no key, endpoint, typed secret or unknown value when a phone edits another field."""
    before = _web_state()
    phone.store(before, other="web only")
    seen = _phone_state(phone)
    assert "example.com" not in json.dumps(seen["optimizer"])
    seen["task"]["objective"] = "Changed on the phone."
    seen["optimizer"]["reflectionModel"] |= {"temperature": 0.5}
    seen["optimizer"]["reflectionModel"]["extra"]["reasoning_effort"] = "high"
    assert phone.save(seen).json()["changed"] is True

    before["task"]["objective"] = "Changed on the phone."
    before["optimizer"]["reflectionModel"]["temperature"] = 0.5
    before["optimizer"]["reflectionModel"]["extra"]["reasoning_effort"] = "high"
    assert _stored(phone) == before
    slot = phone.client.get(_DRAFT, params=_CHAT, headers=phone.other).json()
    assert slot["draft"]["values"]["other"] == "web only"
    assert not [text for text in phone.answers if "-value" in text or "-key" in text or "web only" in text]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "b/other"},
        {"token_source": "byok"},
        {"byok_provider": "openai"},
        {"extra": {"reasoning_effort": "low", "opts": {"n": 1}, "vm_address": "evil.example.com"}},
    ],
)
def test_a_changed_model_or_target_gets_no_hidden_part(phone: _Phone, change: dict[str, Any]) -> None:
    """A key never moves to another model, provider or host; the other models keep theirs."""
    before = _web_state()
    phone.store(before)
    seen = _phone_state(phone)
    seen["optimizer"]["reflectionModel"] |= change
    assert phone.save(seen).json()["changed"] is True
    after = _stored(phone)["optimizer"]
    assert after["reflectionModel"] == seen["optimizer"]["reflectionModel"]
    assert after["taskModel"] == before["optimizer"]["taskModel"]


def test_a_part_leaves_with_its_model_or_secret_and_does_not_shift(phone: _Phone) -> None:
    """After a delete, each part that stays is still with its own model and its own secret name."""
    before = _web_state()
    phone.store(before)
    seen = _phone_state(phone)
    del seen["optimizer"]["extraReflectionModels"][0]
    seen["optimizer"]["taskModel"] = None
    # The task model's name in another place is not the task model.
    seen["workspace"]["metricModel"] = {"name": "a/task"}
    del seen["task"]["repo"]["secrets"][0]
    assert phone.save(seen).json()["changed"] is True
    after = _stored(phone)
    assert after["optimizer"]["extraReflectionModels"] == before["optimizer"]["extraReflectionModels"][1:]
    assert (after["optimizer"]["taskModel"], after["workspace"]["metricModel"]) == (None, {"name": "a/task"})
    assert after["task"]["repo"]["secrets"] == before["task"]["repo"]["secrets"][1:]
    assert "ONE-value" not in json.dumps(after)


def test_two_models_of_one_name_never_swap_their_endpoints(phone: _Phone) -> None:
    """With one name twice, a list that the phone did not change keeps all; after a delete no part is guessed."""
    before = _web_state()
    before["optimizer"]["extraReflectionModels"] = [_hidden_model("a/x", "first"), _hidden_model("a/x", "second")]
    phone.store(before)
    assert phone.save(_phone_state(phone)).json()["changed"] is True
    assert _stored(phone) == before
    seen = _phone_state(phone)
    del seen["optimizer"]["extraReflectionModels"][0]
    assert phone.save(seen).json()["changed"] is True
    left = _stored(phone)["optimizer"]["extraReflectionModels"]
    assert left == seen["optimizer"]["extraReflectionModels"]


@pytest.mark.parametrize("change", [{"repository": "example/other"}, {"provider": "gitlab"}])
def test_a_typed_secret_stays_with_its_repository(phone: _Phone, change: dict[str, Any]) -> None:
    """Another repository keeps the names, and the person types the values again."""
    phone.store(_web_state())
    seen = _phone_state(phone)
    seen["task"]["repo"] |= change
    assert phone.save(seen).json()["changed"] is True
    secrets_after = _stored(phone)["task"]["repo"]["secrets"]
    assert [(item["name"], item["value"]) for item in secrets_after] == [("ONE", ""), ("TWO", "")]


def test_a_restored_draft_counts_its_whole_size(phone: _Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The size limit reads the draft with the kept parts, so a phone cannot store more than the web."""
    state = _web_state()
    state["task"]["repo"]["secrets"][0]["value"] = "v" * 5000
    phone.store(state)
    monkeypatch.setattr(setup_draft, "SETUP_DRAFT_MAX_BYTES", 8000)
    seen = _phone_state(phone)
    seen["task"]["background"] = "b" * 3000
    assert phone.save(seen).status_code == 413


_ROLES_TOOL = "set_column_roles_datasets_column_roles_post"


async def _turn(
    phone: _Phone, *patches: Any, phone_owner: str | None = ALICE, tool: str = _ROLES_TOOL
) -> list[dict[str, Any]]:
    """Run a chat turn whose tools return wizard patches, and collect the tool results that the client gets.

    Each tool runs in the agent's own wrapper. The model must read the same ``setup_draft`` as the client, with
    a note for each field that was not saved; the note is left out here.

    Args:
        phone: The phone whose chat runs.
        *patches: Each a patch, or a function to call between two tools.
        phone_owner: The account of a phone turn, or ``None`` for a web turn.
        tool: The first tool's name; each later one is the tool that sets column roles.

    Returns:
        The results.
    """
    store, chat = phone.setup.api.store, _CHAT["conversation_id"]
    turn = PhoneTurn(store, phone_owner, chat) if phone_owner else None
    flag = _TurnAuthoringFlag()
    flag.save_setup = turn.save if turn else None
    events: list[dict[str, Any]] = []
    read: list[dict[str, Any]] = []

    async def source() -> Any:
        """Run one write tool for each patch and yield its events."""
        for number, patch in enumerate(patches):
            if callable(patch):
                await asyncio.to_thread(patch)
                continue
            func = AsyncMock(return_value=json.dumps({"wizard_state": patch}))
            name = _ROLES_TOOL if number else tool
            wrapped_tool = _ApprovalGatedTool(
                func, name, "full_access", ApprovalRegistry(), events.append, asyncio.get_running_loop(), None, {}, flag
            )
            call = asyncio.create_task(wrapped_tool._async_body())
            try:
                while not call.done() or events:
                    while events:
                        yield events.pop(0)
                    await asyncio.sleep(0.001)
                read.append(json.loads(await call))
            finally:
                call.cancel()
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    wrapped = agent_mod._wrap_with_persistence(
        source(), job_store=store, title="t", phone_turn=turn, conversation_id=chat
    )
    shown = [event["data"]["result"] async for event in wrapped if event["event"] == "tool_end"]
    for result in shown:
        # Only the chat's card shows the old values.
        result.pop("previous", None)
    assert read == shown
    for result in shown:
        saved = result.get("setup_draft", {})
        assert ("skipped" in saved) is ("note" in saved)
        saved.pop("note", None)
    return shown


def _unsaved(patch: dict[str, Any], reason: str, revision: int, **more: str) -> list[dict[str, Any]]:
    """Give the result of a turn whose one patch was not saved."""
    saved = {"revision": revision, "fields": [], "skipped": list(patch), "reason": reason, **more}
    return [{"wizard_state": patch, "setup_draft": saved}]


@pytest.fixture
def no_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off the chat embedding that a stored turn queues."""
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *_args, **_kwargs: None)


_PATCH = {
    "job_name": "Phone run",
    "task_objective": "Make the build faster.",
    "repository": "example/site",
    "repo_branch": "dev",
    "optimizer_choice": "gepa",
    "reflection_model_config": {"name": "openrouter/acme/large"},
    "max_cost_cents": 700,
}


@pytest.mark.usefixtures("no_embed")
async def test_a_phone_turn_saves_the_setup_with_no_page_open(phone: _Phone) -> None:
    """The review shows the agent's fields and the submit runs them, with no save from the phone."""
    code = "def score(repo_path, case=None):\n    return 1.0\n"
    files = {"workspace_files": {"src/a.py": "A = 1"}, "ascent_toml": _CONTRACT, "workspace_base": "a" * 40}
    results = await _turn(phone, _PATCH, {"metric_code": code}, files)
    assert [result["setup_draft"]["revision"] for result in results] == [1, 2, 3]
    assert results[1]["setup_draft"]["fields"] == ["metric_code"]
    review = phone.call("GET", f"{_DRAFT}/review", params=_CHAT).json()
    assert (review["name"], review["branch"], review["engine"]) == ("Phone run", "dev", "gepa")
    assert (review["max_cost_cents"], review["metric"]["text"], review["ready"]) == (700, code, True)
    assert review["changed_files"] == ["ascent.toml", "src/a.py"]
    assert phone.setup.row_of("phone-chat", ALICE).lock_client_id is None
    submit = {
        **_CHAT,
        "revision": review["revision"],
        "max_cost_cents": 20,
        "payments": [{"role": "reflection_model", "token_source": "managed"}],
    }
    run = phone.call("POST", f"{_DRAFT}/submit", json=submit, headers={"Idempotency-Key": "k"})
    assert (run.status_code, run.json()["name"]) == (201, "Phone run"), run.text
    # Nobody chose to publish the run, so it is private, as one that starts in the web app.
    with Session(phone.setup.engine) as session:
        job = session.scalars(select(JobModel)).one()
        assert job.payload is not None
        assert job.payload["is_private"] is True


@pytest.mark.usefixtures("no_embed")
async def test_a_phone_that_saves_the_patch_itself_breaks_nothing(phone: _Phone) -> None:
    """During and after the turn the phone can save: a current save lands, and a stale one gets the draft back."""
    answers: list[Any] = []

    def save_too() -> None:
        """Save the same field, from the current and from an old revision."""
        state = _phone_state(phone)
        state["meta"]["description"] = "From the phone."
        answers.append(phone.save(state).json())
        old = {**_CHAT, "base_revision": 1}
        answers.append(phone.call("PUT", _DRAFT, params=old, json={"left_at": 1, "values": _values(state)}).json())

    await _turn(phone, _PATCH, save_too, {"task_background": "CI is slow."})
    assert [answer["changed"] for answer in answers] == [True, False]
    state = _stored(phone)
    assert state["meta"] | {"name": "Phone run", "description": "From the phone."} == state["meta"]
    assert (state["task"]["objective"], state["task"]["background"]) == ("Make the build faster.", "CI is slow.")


@pytest.mark.usefixtures("no_embed")
async def test_an_open_page_keeps_its_setup_during_a_phone_turn(phone: _Phone) -> None:
    """A page with the lease saves its own setup, so the server writes nothing beside it."""
    revision = phone.store(_web_state())
    page = {**_CHAT, "writer": "page-1"}
    assert phone.client.post(f"{_DRAFT}/lock", json=page, headers=phone.other).json()["held"] is True
    assert await _turn(phone, _PATCH) == _unsaved(_PATCH, "locked", revision)
    row = phone.setup.row_of("phone-chat", ALICE)
    assert (row.revision, row.lock_client_id) == (revision, "page-1")


@pytest.mark.usefixtures("no_embed")
async def test_a_page_that_opens_during_a_phone_turn_waits_for_its_end(phone: _Phone) -> None:
    """The turn holds the free lease from its first save, so no later write of the agent is lost."""
    held: list[dict[str, Any]] = []

    def open_page() -> None:
        """Open the setup in the web app."""
        page = {**_CHAT, "writer": "page-1", "take_over": True}
        held.append(phone.client.post(f"{_DRAFT}/lock", json=page, headers=phone.other).json())

    await _turn(phone, _PATCH, open_page, {"task_background": "Later."})
    assert (held[0]["held"], held[0]["agent"]) == (False, True)
    assert _stored(phone)["task"]["background"] == "Later."
    open_page()
    assert held[1]["held"] is True


@pytest.mark.usefixtures("no_embed")
async def test_the_phones_own_lease_stays_and_the_turn_saves(phone: _Phone) -> None:
    """A phone on its setup screen holds the lease; the agent's fields still reach the draft."""
    lock = {**_CHAT, "writer": "phone-1"}
    phone.call("POST", f"{_DRAFT}/lock", json=lock)
    results = await _turn(phone, _PATCH)
    assert results[0]["setup_draft"]["revision"] == 1
    assert phone.setup.row_of("phone-chat", ALICE).lock_client_id == "phone-1"


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize("tool", ["start_optimization", "update_wizard_state"])
async def test_a_phone_saves_beside_a_phone_turn_that_holds_the_lease(phone: _Phone, tool: str) -> None:
    """The phone turn's lease lets the phone save, keeps each page out and reads as the agent's to an old page."""
    seen: dict[str, Any] = {}

    def other_clients() -> None:
        """Save from the phone and try to edit from a page while the turn runs."""
        page = {**_CHAT, "writer": "page-1", "take_over": True}
        seen["page"] = phone.client.post(f"{_DRAFT}/lock", json=page, headers=phone.other).json()
        body = {"left_at": 1, "values": _values(_state())}
        params = {**_CHAT, "base_revision": 1, "writer": "page-1"}
        seen["page save"] = phone.client.put(_DRAFT, params=params, json=body, headers=phone.other).status_code
        seen["phone save"] = phone.save(_state(task={"background": "From the phone."})).status_code

    first = {"start_optimization": {}, "update_wizard_state": _PATCH}[tool]
    results = await _turn(phone, first, other_clients, {"job_description": "Later."}, tool=tool)
    assert (seen["page"]["held"], seen["page"]["agent"]) == (False, True)
    assert (seen["page save"], seen["phone save"]) == (409, 200)
    assert results[-1]["setup_draft"]["fields"] == ["job_description"]
    state = _stored(phone)
    assert (state["task"]["background"], state["meta"]["description"]) == ("From the phone.", "Later.")
    assert phone.setup.row_of("phone-chat", ALICE).lock_client_id is None


@pytest.mark.usefixtures("no_embed")
async def test_a_phone_cannot_save_during_a_web_turn_that_holds_the_lease(phone: _Phone) -> None:
    """The open page saves a web turn's fields after the turn, so a phone's save would make that save stale."""
    revision = phone.store(_state())
    saves: list[Any] = []

    def save() -> None:
        """Save from the phone while the web turn runs."""
        saves.append(phone.save(_state(task={"background": "From the phone."})))

    await _turn(phone, {}, save, phone_owner=None, tool="start_optimization")
    assert (saves[0].status_code, _code(saves[0])) == (409, "wizard.setup_draft.locked")
    assert phone.setup.row_of("phone-chat", ALICE).revision == revision


@pytest.mark.usefixtures("no_embed")
async def test_a_phone_turn_saves_nothing_beside_a_web_turn(phone: _Phone) -> None:
    """The agent's save of a phone turn also waits for the web turn's page, and neither turn frees the other's lease."""
    revision = phone.store(_state())
    setup_draft.hold_agent_setup_lock(phone.setup.engine, "phone-chat", 60)
    assert await _turn(phone, _PATCH) == _unsaved(_PATCH, "locked", revision)
    row = phone.setup.row_of("phone-chat", ALICE)
    assert (row.revision, row.lock_client_id) == (revision, setup_draft.AGENT_CLIENT_ID)
    setup_draft.release_agent_setup_lock(phone.setup.engine, "phone-chat")

    setup_draft.hold_agent_setup_lock(phone.setup.engine, "phone-chat", 60, setup_draft.PHONE_TURN_CLIENT_ID)
    setup_draft.hold_agent_setup_lock(phone.setup.engine, "phone-chat", 60)
    setup_draft.release_agent_setup_lock(phone.setup.engine, "phone-chat")
    assert phone.setup.row_of("phone-chat", ALICE).lock_client_id == setup_draft.PHONE_TURN_CLIENT_ID


@pytest.mark.usefixtures("no_embed")
async def test_a_web_turn_saves_nothing_on_the_server(phone: _Phone) -> None:
    """The page of a web or Mac turn applies the patch itself, so its answer and draft stay as before."""
    assert await _turn(phone, _PATCH, phone_owner=None) == [{"wizard_state": _PATCH}]
    # A guest's turn in another person's chat writes no draft of the owner.
    refused = _unsaved(_PATCH, "refused", 0, code="agent.conversation.not_found")
    assert await _turn(phone, _PATCH, phone_owner="bob") == refused
    assert phone.call("GET", _DRAFT, params=_CHAT).json()["draft"] is None


@pytest.mark.usefixtures("no_embed")
async def test_an_agent_write_keeps_hidden_parts_and_moves_none(phone: _Phone) -> None:
    """The agent's save follows the rule of a phone's save."""
    before = _web_state()
    phone.store(before, other="web only")
    same = {"reflection_model_config": {"name": "a/reflect", "temperature": 0.1}, "task_background": "b"}
    await _turn(phone, same)
    kept = _stored(phone)
    model = kept["optimizer"]["reflectionModel"]
    assert (model["temperature"], model["base_url"], model["api_key"]) == (0.1, "https://reflect.example.com", "top")
    assert kept["task"]["repo"]["secrets"] == before["task"]["repo"]["secrets"]
    await _turn(phone, {"model_config": {"name": "a/new"}, "repository": "example/other"})
    moved = _stored(phone)
    assert moved["optimizer"]["taskModel"] == {"name": "a/new", "token_source": "managed"}
    assert [item["value"] for item in moved["task"]["repo"]["secrets"]] == ["", ""]
    assert phone.client.get(_DRAFT, params=_CHAT, headers=phone.other).json()["draft"]["values"]["other"] == "web only"


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize("before", [[], [_PATCH]], ids=["before-the-first-tool", "between-two-tools"])
async def test_a_submit_during_the_turn_is_not_undone_by_a_later_write(phone: _Phone, before: list[Any]) -> None:
    """After the draft became a run, the same turn does not bring a part of it back."""
    phone.store(_state())

    def delete() -> None:
        """End the setup as a submit does."""
        row = phone.setup.row_of("phone-chat", ALICE)
        setup_draft.finish_setup_submit(
            phone.setup.engine, ALICE, "phone-chat", revision=row.revision, client_id=None, submitted=True
        )

    results = await _turn(phone, *before, delete, {"task_background": "Later."})
    assert results[-1]["setup_draft"]["reason"] == "deleted"
    assert phone.call("GET", _DRAFT, params=_CHAT).json()["draft"] is None


@pytest.mark.usefixtures("no_embed")
async def test_a_discard_during_the_turn_is_not_called_a_run(phone: _Phone) -> None:
    """The person discards the setup in a web page. The turn brings nothing back and does not say that a run started."""
    phone.store(_state())

    def discard() -> None:
        """Delete the setup as the web page does."""
        params = {**_CHAT, "revision": phone.setup.row_of("phone-chat", ALICE).revision}
        assert phone.client.delete(_DRAFT, params=params, headers=phone.other).json()["changed"] is True

    results = await _turn(phone, discard, {"task_background": "Later."})
    answer = results[-1]["setup_draft"]
    assert (answer["reason"], answer["fields"], answer["skipped"]) == ("deleted", [], ["task_background"])
    assert "Do not say that a run started" in phone_turn._REASON_NOTES["deleted"]
    assert phone.call("GET", _DRAFT, params=_CHAT).json()["draft"] is None


@pytest.mark.usefixtures("no_embed")
async def test_a_phone_submits_during_its_turn(phone: _Phone) -> None:
    """The turn's lease does not stop the reviewed revision, and the turn then writes nothing back."""
    code = "def score(repo_path, case=None):\n    return 1.0\n"
    files = {"workspace_files": {"src/a.py": "A = 1"}, "ascent_toml": _CONTRACT, "workspace_base": "a" * 40}
    payments = [{"role": "reflection_model", "token_source": "managed"}]
    answers: list[Any] = []

    def submit() -> None:
        """Review the setup and start the run while the turn holds the lease."""
        assert phone.setup.row_of("phone-chat", ALICE).lock_client_id == setup_draft.PHONE_TURN_CLIENT_ID
        review = phone.call("GET", f"{_DRAFT}/review", params=_CHAT).json()
        body = {**_CHAT, "revision": review["revision"], "max_cost_cents": 20, "payments": payments}
        for revision in (review["revision"] - 1, review["revision"]):
            sent = {**body, "revision": revision}
            headers = {"Idempotency-Key": f"k-{revision}"}
            answers.append(phone.call("POST", f"{_DRAFT}/submit", json=sent, headers=headers))

    results = await _turn(phone, _PATCH, {"metric_code": code}, files, submit, {"task_background": "Later."})
    assert (answers[0].status_code, _code(answers[0])) == (409, "wizard.setup_draft.changed")
    assert answers[1].status_code == 201, answers[1].text
    assert results[-1]["setup_draft"]["reason"] == "deleted"
    assert phone.call("GET", _DRAFT, params=_CHAT).json()["draft"] is None


def test_a_phone_cannot_name_itself_as_a_page(phone: _Phone) -> None:
    """The server saves nothing beside a page's lease, so a phone with such an id would lose its agent's setup."""
    lock = {**_CHAT, "writer": "page-1"}
    refused = phone.call("POST", f"{_DRAFT}/lock", json=lock)
    assert (refused.status_code, _code(refused)) == REFUSED
    params = {**_CHAT, "base_revision": 0, "writer": "page-1"}
    refused = phone.call("PUT", _DRAFT, params=params, json={"left_at": 1, "values": _values(_state())})
    assert (refused.status_code, _code(refused)) == REFUSED
    assert phone.client.post(f"{_DRAFT}/lock", json=lock, headers=phone.other).json()["held"] is True


@pytest.mark.usefixtures("no_embed")
async def test_a_failed_save_does_not_stop_the_turn(phone: _Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The model and the phone still get the patch, with the mark that nothing was saved."""

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Lose the database."""
        raise RuntimeError("database gone")

    monkeypatch.setattr(phone_turn, "save_turn_patch", fail)
    assert await _turn(phone, _PATCH) == _unsaved(_PATCH, "failed", 0)


def test_a_new_source_drops_the_files_of_the_old_one() -> None:
    """The patch follows the web form: another repository or branch drops the draft files and the pinned commit."""
    state = _state(workspace={"files": {"a.py": "1"}, "filesBase": "b" * 40})
    state["task"]["repo"] |= {"commit": "c" * 40, "createdBySkynet": True}
    moved, fields, skipped = apply_wizard_patch(
        state, {"repository": "example/other", "repo_branch": "dev", "seed": 3, "screen_notes": []}
    )
    assert skipped == ["seed"]
    repo = moved["task"]["repo"]
    assert (repo["repository"], repo["branch"], repo["commit"], repo["createdBySkynet"]) == (
        "example/other",
        "dev",
        "",
        False,
    )
    assert moved["workspace"]["files"] == {}
    assert "filesBase" not in moved["workspace"]
    assert fields == ["repository", "repo_branch"]
    same, _, _ = apply_wizard_patch(state, {"repository": "example/site"})
    assert same == state
    folder = _state()
    folder["task"]["repo"]["localPath"] = "/work"
    both = {"repository": "example/other", "repo_branch": "x"}
    assert apply_wizard_patch(folder, both) == (folder, [], ["repository", "repo_branch"])


def test_a_key_replay_comes_before_the_revision_the_lease_and_the_balance(phone: _Phone) -> None:
    """A repeat after a lost reply gets the first run, also with a new draft, another lease and no money."""
    phone.call("POST", f"{_DRAFT}/lock", json={**_CHAT, "writer": "phone-1"})
    body = {"left_at": 1, "values": _values(_state())}
    saved = phone.call("PUT", _DRAFT, params={**_CHAT, "base_revision": 0, "writer": "phone-1"}, json=body).json()
    submit = {
        **_CHAT,
        "revision": saved["revision"],
        "max_cost_cents": 20,
        "payments": [{"role": "reflection_model", "token_source": "managed"}],
        "writer": "phone-1",
    }
    first = phone.call("POST", f"{_DRAFT}/submit", json=submit, headers={"Idempotency-Key": "k"})
    assert first.status_code == 201, first.text
    phone.store(_state())
    phone.client.post(f"{_DRAFT}/lock", json={**_CHAT, "writer": "page-1", "take_over": True}, headers=phone.other)
    with Session(phone.setup.engine) as session:
        customer = session.get(BillingCustomerModel, ALICE)
        assert customer is not None
        customer.balance_cents = 0
        session.commit()
    again = phone.call("POST", f"{_DRAFT}/submit", json=submit, headers={"Idempotency-Key": "k"})
    assert (again.status_code, again.json()["optimization_id"]) == (201, first.json()["optimization_id"])
    assert phone.setup.row_of("phone-chat", ALICE).deleted is False


_AGENT = json.loads((_CONTRACTS / "agent-patch.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", _AGENT["cases"], ids=lambda case: case["name"])
def test_an_agent_patch_gives_the_setup_of_the_open_page(case: dict[str, Any]) -> None:
    """The server's mapping gives the result that the TypeScript test gets from the web handler."""
    state = _state(**case.get("state", {}))
    before = copy.deepcopy(state)
    after, fields, skipped = apply_wizard_patch(state, case["patch"])
    assert {part: value for part, value in after.items() if value != before[part]} == case["result"]
    assert (sorted(fields), skipped) == (sorted(case["patch"]), [])
    assert state == before


def test_the_server_saves_or_names_each_key_of_the_open_page() -> None:
    """A key that the web handler applies is in a case, or the server says that it did not save it."""
    covered = {key for case in _AGENT["cases"] for key in case["patch"]}
    assert covered == set(_AGENT["keys"]) - set(_AGENT["notSavedByServer"])
    unsaved = dict.fromkeys(_AGENT["notSavedByServer"], "x")
    assert apply_wizard_patch(_state(), unsaved)[1:] == ([], _AGENT["notSavedByServer"])
    refused = dict.fromkeys(_AGENT["refusedInPhoneChat"], True)
    assert apply_wizard_patch(_state(), refused) == (_state(), [], _AGENT["refusedInPhoneChat"])
    wrong = {"task_objective": 3, "optimizer_choice": "other", "max_cost_cents": -1, "workspace_files": {"a": 1}}
    assert apply_wizard_patch(_state(), wrong) == (_state(), [], list(wrong))


@pytest.mark.usefixtures("no_embed")
async def test_the_phone_learns_what_the_turn_did_not_save(phone: _Phone) -> None:
    """The result names each such field, also when the patch has no other one, and the agent's tool refuses a dataset."""
    results = await _turn(phone, {"task_background": "b", "input_fields": ["q"]}, {"expected_field": "a"})
    assert [result["setup_draft"] for result in results] == [
        {"revision": 1, "fields": ["task_background"], "skipped": ["input_fields"]},
        {"revision": 1, "fields": [], "skipped": ["expected_field"]},
    ]
    refused = phone.call("POST", "/wizard/update", json={"staged_dataset_id": "st-1"})
    assert (refused.status_code, _code(refused)) == REFUSED
    web = phone.client.post("/wizard/update", json={"staged_dataset_id": "st-1"}, headers=phone.other)
    assert web.json() == {"wizard_state": {"staged_dataset_id": "st-1"}}


@pytest.mark.usefixtures("no_embed")
async def test_a_file_that_the_agent_deletes_leaves_the_draft(phone: _Phone) -> None:
    """The agent's delete is saved, and the phone itself still cannot add one."""
    base = "a" * 40
    results = await _turn(
        phone,
        {"workspace_files": {"notes.md": "n", "src/a.py": "A = 1"}, "workspace_base": base},
        {"workspace_deleted": ["notes.md"], "workspace_base": base},
        {"workspace_files": {"notes.md": "again"}, "workspace_base": base},
    )
    assert [result["setup_draft"]["revision"] for result in results] == [1, 2, 3]
    assert results[1]["setup_draft"]["fields"] == ["workspace_deleted", "workspace_base"]
    workspace = _stored(phone)["workspace"]
    assert (workspace["files"], workspace["deleted"]) == ({"notes.md": "again", "src/a.py": "A = 1"}, [])
    seen = _phone_state(phone)
    seen["workspace"]["deleted"] = ["src/b.py"]
    assert phone.save(seen).status_code == 403


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize(
    "patch", [{"workspace_files": {"a.py": "x"}}, {"ascent_toml": "[metric]"}], ids=["file", "contract"]
)
async def test_the_agent_writes_a_file_that_it_deleted_before(phone: _Phone, patch: dict[str, Any]) -> None:
    """The written file leaves the list of deletes, and the other deletes stay."""
    base = "a" * 40
    gone = ["a.py", "ascent.toml", "b.py"]
    results = await _turn(phone, {"workspace_deleted": gone, "workspace_base": base}, patch)
    assert results[1]["setup_draft"] == {"revision": 2, "fields": list(patch)}
    written = "a.py" if "workspace_files" in patch else "ascent.toml"
    assert _stored(phone)["workspace"]["deleted"] == [path for path in gone if path != written]


@pytest.mark.usefixtures("no_embed")
async def test_a_refused_save_names_each_field(phone: _Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent and the app learn that nothing was saved, and the draft stays as it was."""
    await _turn(phone, {"task_background": "first"})

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the save as a full storage does."""
        raise DomainError("wizard.setup_draft.too_large", status=413)

    monkeypatch.setattr(phone_turn, "save_chat_setup_draft", refuse)
    results = await _turn(phone, {"task_background": "b", "input_fields": ["q"]})
    assert results[0]["setup_draft"] == {
        "revision": 1,
        "fields": [],
        "skipped": ["task_background", "input_fields"],
        "reason": "refused",
        "code": "wizard.setup_draft.too_large",
    }
    assert _stored(phone)["task"]["background"] == "first"


_FOLDER = {"localPath": "/Users/alice/work", "repository": "", "branch": "", "commit": ""}


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize(
    "patch",
    [
        {"workspace_deleted": ["src/a.py"]},
        {"workspace_files": {"src/a.py": "x"}},
        {"workspace_base": "a" * 40},
        {"ascent_toml": _CONTRACT},
        {"metric_code": "M = 2"},
        {"run_code": "R = 2"},
        {"repository": "example/other"},
        {"repo_branch": "dev"},
    ],
    ids=lambda patch: next(iter(patch)),
)
async def test_a_phone_turn_changes_no_code_of_a_mac_folder(phone: _Phone, patch: dict[str, Any]) -> None:
    """A run of the Mac app acts on the person's folder, so the turn names such a key and saves the others."""
    state = _state(workspace={"files": {"src/b.py": "1"}, "deleted": ["src/c.py"]})
    state["task"]["repo"] |= _FOLDER
    revision = phone.store(state)
    before = _stored(phone)
    results = await _turn(phone, patch, {**patch, "task_background": "Saved."})
    assert results[0]["setup_draft"] == {"revision": revision, "fields": [], "skipped": list(patch)}
    assert results[1]["setup_draft"] == {
        "revision": revision + 1,
        "fields": ["task_background"],
        "skipped": list(patch),
    }
    before["task"]["background"] = "Saved."
    assert _stored(phone) == before


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize(("cents", "uncapped"), [(500, False), (None, True)])
async def test_the_agents_limit_holds_on_a_mac_folder(phone: _Phone, cents: int | None, uncapped: bool) -> None:
    """Such a setup starts at "No limit", so the agent's limit also sets that choice, as in the Mac app."""
    state = _state(optimizer={"budgetUncapped": not uncapped, "budgetUncappedForced": True, "maxCostCents": 100})
    state["task"]["repo"] |= _FOLDER
    phone.store(state)
    results = await _turn(phone, {"max_cost_cents": cents})
    assert results[0]["setup_draft"]["fields"] == ["max_cost_cents"]
    optimizer = _stored(phone)["optimizer"]
    limit = (optimizer["maxCostCents"], optimizer["budgetUncapped"], optimizer["budgetUncappedForced"])
    assert limit == (cents, uncapped, False)


@pytest.mark.parametrize(
    ("part", "fields"),
    [
        ("repo", {"setupCommand": "make other"}),
        ("repo", {"editablePaths": ["other"]}),
        ("workspace", {"files": {"src/a.py": "x"}}),
        ("workspace", {"filesBase": "a" * 40}),
        ("workspace", {"metricCode": "M = 2"}),
        ("workspace", {"runCode": "R = 2"}),
        ("workspace", {"deleted": ["src/a.py"]}),
    ],
)
def test_a_phone_changes_no_code_of_a_mac_folder(phone: _Phone, part: str, fields: dict[str, Any]) -> None:
    """A phone's own save follows the rule of its agent."""
    state = _state()
    state["task"]["repo"] |= _FOLDER
    phone.store(state)
    (state["task"]["repo"] if part == "repo" else state[part]).update(fields)
    refused = phone.save(state)
    assert (refused.status_code, _code(refused)) == REFUSED


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize("stored", [True, False])
async def test_a_run_start_in_a_phone_turn_leaves_an_open_page_alone(phone: _Phone, stored: bool) -> None:
    """The page keeps its lease, so its unsaved edits reach the draft after the turn."""
    revision = phone.store(_web_state()) if stored else 0
    page = {**_CHAT, "writer": "page-1"}
    assert phone.client.post(f"{_DRAFT}/lock", json=page, headers=phone.other).json()["held"] is True
    results = await _turn(phone, {}, _PATCH, tool="start_optimization")
    assert results == [{"wizard_state": {}}, *_unsaved(_PATCH, "locked", revision)]
    row = phone.setup.row_of("phone-chat", ALICE)
    assert (row.revision, row.lock_client_id) == (revision, "page-1")
    saved = phone.client.put(
        _DRAFT,
        params={**page, "base_revision": revision},
        json={"left_at": 1, "values": _values(_state(task={"background": "Unsaved."}))},
        headers=phone.other,
    )
    assert saved.json()["changed"] is True


@pytest.mark.parametrize("holder", ["page-1", setup_draft.AGENT_CLIENT_ID, "submit:1", "phone-1", None])
@pytest.mark.parametrize("stored", [True, False])
def test_a_phone_starts_no_setup_over_another_client(phone: _Phone, holder: str | None, stored: bool) -> None:
    """The tool writes a new or cloned setup only when no page, web turn or submit holds the draft."""
    revision = phone.store(_state()) if stored else 0
    with Session(phone.setup.engine) as session:
        session.add(
            JobModel(
                optimization_id="old",
                username=ALICE,
                status="failed",
                created_at=datetime.now(UTC),
                payload={
                    "objective": "Clone me",
                    "target": {"kind": "repo", "repo": {"repository": "acme/bot", "editable_paths": ["."]}},
                    "scorer": {"metric_code": "M = 1"},
                },
                payload_overview={"username": ALICE, "optimization_type": "blackbox"},
            )
        )
        if holder:
            setup_draft._take_lease(session, ALICE, "phone-chat", holder, 60, take_over=False)
        session.commit()
    free = holder in (None, "phone-1")
    start = "/agent/optimization/start"
    clone = {**_CHAT, "clone_from": "old", "replace": True}
    for body, writes in ((_CHAT, not stored), (clone, True)):
        answer = phone.call("POST", start, json=body)
        if free or not writes:
            assert answer.json()["status"] == "queued"
            revision += writes
        else:
            assert (answer.status_code, _code(answer)) == (409, "wizard.setup_draft.locked")
        if holder or stored or writes:
            row = phone.setup.row_of("phone-chat", ALICE)
            assert (row.revision, row.lock_client_id) == (revision, holder)


@pytest.mark.usefixtures("no_embed")
async def test_the_end_of_one_phone_turn_does_not_stop_another(phone: _Phone) -> None:
    """Both turns save. A page that opens in the gap between the leases keeps its setup."""
    seen: dict[str, Any] = {}

    def other_turn() -> None:
        """Run a second turn of the chat to its end, inside the first one."""
        seen["second"] = asyncio.run(_turn(phone, {"job_description": "Second."}, tool="start_optimization"))

    def open_page() -> None:
        """Open the setup in the web app."""
        page = {**_CHAT, "writer": "page-1"}
        seen["page"] = phone.client.post(f"{_DRAFT}/lock", json=page, headers=phone.other).json()

    later = {"task_background": "First."}
    results = await _turn(phone, _PATCH, other_turn, later, other_turn, open_page, {"task_background": "Lost."})
    assert [result["setup_draft"]["fields"] for result in (seen["second"][0], results[1])] == [
        ["job_description"],
        ["task_background"],
    ]
    assert seen["page"]["held"] is True
    assert results[2]["setup_draft"]["reason"] == "locked"
    state = _stored(phone)
    assert (state["task"]["background"], state["meta"]["description"]) == ("First.", "Second.")
    assert phone.setup.row_of("phone-chat", ALICE).lock_client_id == "page-1"


@pytest.mark.usefixtures("no_embed")
async def test_a_running_submit_is_the_reason_of_an_unsaved_patch(phone: _Phone) -> None:
    """The agent learns that the setup starts a run, not that a window is open."""
    revision = phone.store(_state())
    with Session(phone.setup.engine) as session:
        setup_draft._take_lease(session, ALICE, "phone-chat", "submit:1", 60, take_over=False)
        session.commit()
    assert await _turn(phone, _PATCH) == _unsaved(_PATCH, "submitting", revision)


async def test_a_turn_with_no_own_chat_saves_nothing(phone: _Phone) -> None:
    """A guest's turn names no chat, so its agent learns that nothing was saved, and no lease is taken."""
    turn = PhoneTurn(phone.setup.api.store, ALICE, None)
    turn.start()
    turn.hold()
    saved = await turn.save(_PATCH)
    turn.release()
    assert saved is not None
    assert (saved["reason"], saved["code"]) == ("refused", "agent.conversation.not_found")
    assert await turn.save({"screen_notes": []}) is None
    with Session(phone.setup.engine) as session:
        assert session.get(SetupDraftModel, (ALICE, "phone-chat")) is None


async def test_the_agent_can_write_an_unsaved_field_again(phone: _Phone) -> None:
    """A field that the setup does not hold is no "no change", and a saved one still is."""
    phone.store(_state())
    lock = {**_CHAT, "writer": "page-1"}
    phone.client.post(f"{_DRAFT}/lock", json=lock, headers=phone.other)
    flag = _TurnAuthoringFlag()
    flag.save_setup = PhoneTurn(phone.setup.api.store, ALICE, "phone-chat").save
    patch = {"task_objective": "Faster.", "repository": "example/other", "job_name": "Run"}
    func = AsyncMock(return_value=json.dumps({"wizard_state": patch}))
    loop = asyncio.get_running_loop()
    tool = _ApprovalGatedTool(
        func, "update_wizard_state", "full_access", ApprovalRegistry(), lambda _event: None, loop, None, {}, flag
    )
    first = json.loads(await tool._async_body(**patch))
    assert (first["setup_draft"]["reason"], flag.wizard_patch) == ("locked", {})
    assert (flag.source_changed, flag.job_named) == (False, False)
    with Session(phone.setup.engine) as session:
        row = session.get(SetupDraftModel, (ALICE, "phone-chat"))
        assert row is not None
        row.lock_client_id = None
        session.commit()
    second = json.loads(await tool._async_body(**patch))
    assert second["setup_draft"]["fields"] == list(patch)
    assert (flag.wizard_patch, flag.source_changed, flag.job_named) == (patch, True, True)
    assert "No change" in await tool._async_body(**patch)


@pytest.mark.usefixtures("no_embed")
@pytest.mark.parametrize("holder", [None, "phone-1"])
async def test_a_turn_that_is_cancelled_in_a_save_leaves_no_agent_lease(
    phone: _Phone, monkeypatch: pytest.MonkeyPatch, holder: str | None
) -> None:
    """The end of the turn waits for the running save and frees only the lease that the save took."""
    if holder:
        phone.call("POST", f"{_DRAFT}/lock", json={**_CHAT, "writer": holder})
    running, go_on, ended = threading.Event(), threading.Event(), threading.Event()
    real = phone_turn.save_turn_patch

    def slow(*args: Any, **kwargs: Any) -> Any:
        """Save only after the turn was cancelled."""
        running.set()
        go_on.wait(timeout=10)
        try:
            return real(*args, **kwargs)
        finally:
            ended.set()

    monkeypatch.setattr(phone_turn, "save_turn_patch", slow)
    task = asyncio.create_task(_turn(phone, _PATCH))
    assert await asyncio.to_thread(running.wait, 10)
    task.cancel()
    asyncio.get_running_loop().call_later(0.2, go_on.set)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(ended.wait, 10)
    assert phone.setup.row_of("phone-chat", ALICE).lock_client_id == holder
