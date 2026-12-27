"""Verify the run setup of a phone with real phone tokens: review, submit, restart and what stays closed (SKY-1718)."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Depends
from fastmcp import Client, FastMCP
from pydantic import SecretStr
from sqlalchemy.orm import Session

from core.api.auth import get_authenticated_user, refuse_phone_off_list
from core.api.errors import DomainError
from core.api.mcp_mount import _fastmcp_openapi_components, mount_mcp_on_app
from core.api.model_catalog import CatalogModel
from core.api.phone_auth import AI_CONSENT_TEXT_VERSION
from core.api.phone_setup import WIZARD_SCREEN_KEY, WIZARD_SESSION_KEY
from core.api.routers import desktop_link, models
from core.api.routers.agent_tabs import create_agent_tabs_router
from core.api.routers.dataset_library import create_dataset_library_router
from core.api.routers.desktop_link import create_desktop_link_router
from core.api.routers.models import create_models_router
from core.api.routers.optimizations.lifecycle import register_lifecycle_routes
from core.api.routers.saved_secrets import create_saved_secrets_router
from core.api.routers.wizard import create_wizard_router
from core.config import settings
from core.connectors.saved_secrets import SavedSecretStore
from core.storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from core.storage.models import (
    AgentConversationModel,
    AiConsentModel,
    BillingCustomerModel,
    DatasetShareGrantModel,
    JobModel,
    UserModel,
)
from core.storage.usage import StorageUsage

from .test_desktop_link import _code, _domain_error_json
from .test_phone_auth import ALICE, FORMS, REFUSED, _headers, _mac, _phone
from .test_protected_submissions import harness
from .test_setup_draft_submit import _KEY, _SERVICES, _offered_sandboxes, _save_key, _Setup, _state, setup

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
        # The start of a run needs the consent to outside AI (SKY-1740).
        session.add(AiConsentModel(username=ALICE, text_version=AI_CONSENT_TEXT_VERSION, accepted_at=now))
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
