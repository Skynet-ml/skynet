"""Tests for the environments of the web chat: routes, ownership and the chat's choice."""

from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...sandbox.providers import vercel
from ...service_gateway.agents import chat_environment_setup, chat_storage_hold
from ...service_gateway.agents.chat_environment import (
    DOCKERFILE_MAX_BYTES,
    SETUP_SCRIPT_MAX_BYTES,
    VARIABLES_MAX_BYTES,
    ChatEnvironment,
    VariablesError,
    default_environment_id,
    environment_of_chat,
    had_variables,
    read_variables,
)
from ...service_gateway.agents.chat_environment_setup import COPY_LIFE, SetupFailedError
from ...service_gateway.agents.chat_network import DEFAULT_NETWORK_LEVEL
from ...service_gateway.agents.chat_workspace import WorkspaceError
from ...storage.models import AgentConversationModel, AgentMessageModel, Base, ChatEnvironmentModel
from .. import observability
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import chat_environments as routes
from ..routers.agent_history import create_agent_history_router
from ..routers.chat_environments import (
    ALLOWED_HOSTS_MAX,
    ENVIRONMENTS_MAX,
    IMAGE_MAX_CHARS,
    NAME_MAX_CHARS,
    create_chat_environments_router,
)
from ..routers.generalist_agent import _ensure_conversation

_ALICE = "alice@example.com"
_BOB = "bob@example.com"
_PATH = "/agent/environments"


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Serve the routes over an in-memory database, with a caller that a test can change.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.

    Yields:
        ``client``, ``engine`` and ``user``, the name of the caller.
    """
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    server = FastAPI()
    state = SimpleNamespace(engine=engine, user=_ALICE)

    @server.exception_handler(DomainError)
    async def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error as the app does.

        Args:
            _request: The request.
            exc: The error.

        Returns:
            The error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "params": exc.params})

    store = SimpleNamespace(engine=engine)
    server.include_router(create_chat_environments_router(job_store=store))
    server.include_router(create_agent_history_router(job_store=store))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=state.user, role="user", groups=()
    )
    state.client = TestClient(server)
    yield state
    engine.dispose()


def _create(app: SimpleNamespace, **values: Any) -> dict[str, Any]:
    """Create an environment for the current caller.

    Args:
        app: The served routes.
        **values: The body, beside a name.

    Returns:
        The response body.
    """
    response = app.client.post(_PATH, json={"name": "Web", **values})
    assert response.status_code == 201, response.text
    return response.json()


def _chat(app: SimpleNamespace, owner: str, environment_id: str | None) -> str:
    """Store a chat that names an environment.

    Args:
        app: The served routes.
        owner: The chat's owner.
        environment_id: The stored id, right or wrong.

    Returns:
        The chat's id.
    """
    with Session(app.engine) as session:
        session.add(AgentConversationModel(id="chat-1", username=owner, title="t", environment_id=environment_id))
        session.commit()
    return "chat-1"


def test_each_user_has_a_default_environment_before_the_first_save(app: SimpleNamespace) -> None:
    """The list shows the default one, and reading it writes nothing."""
    (default,) = app.client.get(_PATH).json()["environments"]

    assert (default["id"], default["is_default"]) == (default_environment_id(_ALICE), True)
    assert (default["setup_script"], default["variables"], default["allowed_hosts"]) == ("", "", [])
    with Session(app.engine) as session:
        assert session.query(ChatEnvironmentModel).count() == 0


_DEFAULT_CONFIG = {"instructions": True, "skills": True, "hooks": False, "mcp_servers": False}


def test_the_repository_switches_keep_their_defaults_until_the_user_saves_them(app: SimpleNamespace) -> None:
    """A new and an old environment show the defaults, a save stores them, and an older client resets nothing."""
    (default,) = app.client.get(_PATH).json()["environments"]
    environment = _create(app)
    path = f"{_PATH}/{environment['id']}"
    with Session(app.engine) as session:
        assert session.get_one(ChatEnvironmentModel, environment["id"]).repository_config is None
    assert default["repository_config"] == environment["repository_config"] == _DEFAULT_CONFIG

    chosen = {"instructions": False, "skills": True, "hooks": True, "mcp_servers": True}
    assert app.client.put(path, json={"name": "Web", "repository_config": chosen}).status_code == 200
    for body in ({"name": "Web"}, {"name": "Web", "repository_config": None}):
        assert app.client.put(path, json=body).json()["repository_config"] == chosen
    assert app.client.get(_PATH).json()["environments"][1]["repository_config"] == chosen

    app.user = _BOB
    assert app.client.put(path, json={"name": "Web", "repository_config": _DEFAULT_CONFIG}).status_code == 404
    app.user = _ALICE
    assert app.client.get(_PATH).json()["environments"][1]["repository_config"] == chosen


@pytest.mark.parametrize("value", ["true", 1, None, {}])
def test_a_repository_switch_is_only_true_or_false(app: SimpleNamespace, value: Any) -> None:
    """A value that only looks true turns no program on."""
    body = {"name": "Web", "repository_config": {"hooks": value}}
    assert app.client.post(_PATH, json=body).status_code == 422


def test_the_repository_switches_make_no_new_saved_copy(app: SimpleNamespace) -> None:
    """A switch changes no input of the setup, so the paid copy stays."""
    environment = _create(app, setup_script="make")
    with Session(app.engine) as session:
        session.get_one(ChatEnvironmentModel, environment["id"]).saved_copy = {"id": "copy-1", "key": "k"}
        session.commit()
    body = {"name": "Web", "setup_script": "make", "repository_config": {**_DEFAULT_CONFIG, "hooks": True}}
    assert app.client.put(f"{_PATH}/{environment['id']}", json=body).status_code == 200
    with Session(app.engine) as session:
        assert session.get_one(ChatEnvironmentModel, environment["id"]).saved_copy == {"id": "copy-1", "key": "k"}


def test_the_default_environment_can_be_changed_but_not_archived(app: SimpleNamespace) -> None:
    """A first save creates its row, a second one replaces it, and it always stays."""
    path = f"{_PATH}/{default_environment_id(_ALICE)}"

    for script in ("one", "two"):
        assert app.client.put(path, json={"name": "Mine", "setup_script": script}).status_code == 200
    refused = app.client.post(f"{path}/archive")

    assert (refused.status_code, refused.json()["code"]) == (409, "agent.environment.default_stays")
    assert [row["setup_script"] for row in app.client.get(_PATH).json()["environments"]] == ["two"]


def test_variables_come_back_as_written_and_are_encrypted_at_rest(app: SimpleNamespace) -> None:
    """The owner reads the same text; the database holds no value."""
    text = '# keys\nTOKEN="abc 123"\nEMPTY=\n'
    created = _create(app, variables=text)

    assert created["variables"] == text
    with Session(app.engine) as session:
        stored = session.get_one(ChatEnvironmentModel, created["id"]).variables or ""
    assert stored
    assert "TOKEN" not in stored
    assert "abc" not in stored


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("A=1\nB=2", {"A": "1", "B": "2"}),
        ("A='x y'", {"A": "x y"}),
        ("A=x # note", {"A": "x"}),
        ('A="one\ntwo"', {"A": "one\ntwo"}),
        ("A=", {"A": ""}),
        ("A=1\nA=", {"A": ""}),
        ("A=\nA=1", {"A": "1"}),
        ("A=1\nA=''\nB=2", {"A": "", "B": "2"}),
        ("", {}),
        # A whole key of one line, and a hexadecimal one with the length of a wrapped line.
        (f"KEY={'aB3+' * 11}\nOPT=", {"KEY": "aB3+" * 11, "OPT": ""}),
        (f"KEY={'0a1f' * 16}\nOPT=", {"KEY": "0a1f" * 16, "OPT": ""}),
    ],
)
def test_the_env_format_is_read(text: str, values: dict[str, str]) -> None:
    """Quotes, comments, values over more lines and empty values work."""
    assert read_variables(text) == values


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("A=1\nnot a line", 2),
        ("A=1\n1B=2", 2),
        ('A="open', 1),
        ("\nSKYNET_COMMAND_ID=x", 2),
        # The last line can be the end of a wrapped key, and a key that lost its end must not be saved.
        (f"KEY={'aB3+' * 16}\nQUJD\nOPT=", 1),
        (f"KEY={'aB3+' * 16}\nOPT=", 1),
        (f"KEY={'aB3+' * 19}\nOPT=", 1),
        # Longer than one variable may be.
        (f"KEY={'aB3+' * 5000}\nOPT=", 1),
    ],
)
def test_a_bad_line_is_refused_with_its_number(app: SimpleNamespace, text: str, line: int) -> None:
    """No line is dropped in silence, and the error never shows a value."""
    with pytest.raises(VariablesError) as caught:
        read_variables(text)
    response = app.client.post(_PATH, json={"name": "Web", "variables": text})

    assert caught.value.line == line
    assert (response.status_code, response.json()) == (
        422,
        {"code": "agent.environment.variables_invalid", "params": {"line": line}},
    )


@pytest.mark.parametrize(
    ("values", "code", "params"),
    [
        ({"name": "  "}, "name_invalid", {"limit": NAME_MAX_CHARS}),
        ({"name": "x" * (NAME_MAX_CHARS + 1)}, "name_invalid", {"limit": NAME_MAX_CHARS}),
        ({"setup_script": "x" * (SETUP_SCRIPT_MAX_BYTES + 1)}, "script_too_long", {"limit": 64}),
        ({"setup_script": "א" * (SETUP_SCRIPT_MAX_BYTES // 2 + 1)}, "script_too_long", {"limit": 64}),
        ({"variables": "A=" + "x" * VARIABLES_MAX_BYTES}, "variables_too_long", {"limit": 32}),
        ({"dockerfile": "x" * (DOCKERFILE_MAX_BYTES + 1)}, "dockerfile_too_long", {"limit": 64}),
        ({"allowed_hosts": ["a.example"] * (ALLOWED_HOSTS_MAX + 1)}, "hosts_limit", {"limit": ALLOWED_HOSTS_MAX}),
        ({"allowed_hosts": ["pypi.org", "re:.*"]}, "host_invalid", {"host": "re:.*"}),
        ({"allowed_hosts": ["https://a.example/b"]}, "host_invalid", {"host": "https://a.example/b"}),
        ({"allowed_hosts": ["/" * 5000]}, "host_invalid", {"host": "/" * 100}),
        ({"image": "x" * (IMAGE_MAX_CHARS + 1)}, "image_too_long", {"limit": IMAGE_MAX_CHARS}),
        ({"image": "node:22", "dockerfile": "FROM node:22"}, "image_or_dockerfile", {}),
        # PostgreSQL stores neither a NUL nor half of a surrogate pair.
        *(
            ({field: f"A=x{bad}"}, "character_invalid", {})
            for field in ("name", "setup_script", "variables", "image", "dockerfile")
            for bad in ("\0", "\ud800")
        ),
        ({"allowed_hosts": ["a\0.example"]}, "character_invalid", {}),
    ],
)
def test_values_that_a_sandbox_cannot_use_are_refused(
    app: SimpleNamespace, values: dict[str, Any], code: str, params: dict[str, Any]
) -> None:
    """Each limit has a code that the form can translate, on a new and on a stored environment."""
    body = json.dumps({"name": "Web", **values})
    path = f"{_PATH}/{_create(app)['id']}"
    as_json = {"Content-Type": "application/json"}

    for response in (
        app.client.post(_PATH, content=body, headers=as_json),
        app.client.put(path, content=body, headers=as_json),
    ):
        assert (response.status_code, response.json()) == (
            422,
            {"code": f"agent.environment.{code}", "params": params},
        )


def test_the_hosts_and_the_image_are_stored_clean(app: SimpleNamespace) -> None:
    """Outer spaces, repeats and blank machine fields do not reach the sandbox."""
    created = _create(
        app, name=" Web ", allowed_hosts=[" PyPI.org", "pypi.org", "*.npmjs.org"], image=" node:22 ", dockerfile="\n"
    )

    assert (created["name"], created["allowed_hosts"]) == ("Web", ["pypi.org", "*.npmjs.org"])
    assert (created["image"], created["dockerfile"]) == ("node:22", None)


@pytest.mark.filterwarnings("error::UserWarning")
def test_a_saved_copy_shows_when_it_was_made(app: SimpleNamespace) -> None:
    """The answer holds a real time, so the serializer has nothing to warn about."""
    environment_id = _create(app)["id"]
    made = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    with Session(app.engine) as session:
        session.get_one(ChatEnvironmentModel, environment_id).saved_copy = {
            "id": "copy",
            "key": "k",
            "created_at": made.isoformat(),
        }
        session.commit()

    listed = app.client.get(_PATH).json()["environments"]

    shown = next(item["saved_at"] for item in listed if item["id"] == environment_id)
    assert datetime.fromisoformat(shown) == made


def test_a_user_reaches_only_their_own_environments(app: SimpleNamespace) -> None:
    """Every route answers 404 for another user's environment, and the list hides it."""
    environment_id = _create(app)["id"]
    chat = _chat(app, _BOB, None)
    app.user = _BOB

    statuses = [
        app.client.put(f"{_PATH}/{environment_id}", json={"name": "x"}).status_code,
        app.client.post(f"{_PATH}/{environment_id}/archive").status_code,
        app.client.put(f"{_PATH}/{default_environment_id(_ALICE)}", json={"name": "x"}).status_code,
        app.client.patch(f"/agent/conversations/{chat}", json={"environment_id": environment_id}).status_code,
    ]

    assert statuses == [404] * 4
    assert [row["id"] for row in app.client.get(_PATH).json()["environments"]] == [default_environment_id(_BOB)]


def test_a_chat_takes_an_environment_and_gives_it_back(app: SimpleNamespace) -> None:
    """The choice is stored on the chat; an explicit null goes back to the default."""
    environment_id = _create(app, setup_script="make")["id"]
    path = f"/agent/conversations/{_chat(app, _ALICE, None)}"

    chosen = app.client.patch(path, json={"environment_id": environment_id})
    assert (chosen.status_code, chosen.json()["environment_id"]) == (200, environment_id)
    assert environment_of_chat(app.engine, _ALICE, "chat-1").setup_script == "make"

    assert app.client.patch(path, json={"environment_id": None}).json()["environment_id"] is None
    assert environment_of_chat(app.engine, _ALICE, "chat-1").id == default_environment_id(_ALICE)


def test_a_new_chat_keeps_the_environment_of_its_first_message(app: SimpleNamespace) -> None:
    """The first turn stores the choice, and refuses another user's environment."""
    environment_id = _create(app)["id"]

    chat_id, _ = _ensure_conversation(
        app.engine, conversation_id=None, username=_ALICE, user_message="hi", environment_id=environment_id
    )
    with pytest.raises(DomainError, match="does not exist"):
        _ensure_conversation(
            app.engine, conversation_id=None, username=_BOB, user_message="hi", environment_id=environment_id
        )

    assert environment_of_chat(app.engine, _ALICE, chat_id).id == environment_id


def test_a_fork_keeps_the_environment(app: SimpleNamespace) -> None:
    """A copy of a chat runs in the environment of its source."""
    environment_id = _create(app)["id"]
    chat = _chat(app, _ALICE, environment_id)
    with Session(app.engine) as session:
        session.add(AgentMessageModel(conversation_id=chat, role="user", content="hi"))
        session.commit()

    fork = app.client.post(f"/agent/conversations/{chat}/fork", json={"user_turns": 1})

    assert fork.status_code == 200, fork.text
    assert environment_of_chat(app.engine, _ALICE, fork.json()["id"]).id == environment_id


def test_a_chat_remembers_that_its_box_had_variables(app: SimpleNamespace) -> None:
    """A command can have written a variable to a file, so the mark stays when the variables go; a fork keeps it."""
    environment_id = _create(app, variables="TOKEN=1")["id"]
    chat = _chat(app, _ALICE, None)

    assert not had_variables(app.engine, _ALICE, chat)
    assert app.client.patch(f"/agent/conversations/{chat}", json={"environment_id": environment_id}).status_code == 200
    assert had_variables(app.engine, _ALICE, chat)
    with Session(app.engine) as session:
        session.get_one(ChatEnvironmentModel, environment_id).variables = None
        session.add(AgentMessageModel(conversation_id=chat, role="user", content="hi"))
        session.commit()
    fork = app.client.post(f"/agent/conversations/{chat}/fork", json={"user_turns": 1})

    assert had_variables(app.engine, _ALICE, chat)
    assert had_variables(app.engine, _ALICE, fork.json()["id"])


def test_an_archived_environment_serves_its_chats_but_no_new_one(app: SimpleNamespace) -> None:
    """Archive hides it from the list and from a choice; the chat that uses it keeps it."""
    environment_id = _create(app, setup_script="make")["id"]
    chat = _chat(app, _ALICE, environment_id)

    assert app.client.post(f"{_PATH}/{environment_id}/archive").status_code == 204

    assert len(app.client.get(_PATH).json()["environments"]) == 1
    again = app.client.patch(f"/agent/conversations/{chat}", json={"environment_id": environment_id})
    assert again.status_code == 404
    assert environment_of_chat(app.engine, _ALICE, chat).setup_script == "make"


@pytest.mark.parametrize("stored", ["missing", "foreign"])
def test_a_chat_never_loads_another_users_environment(app: SimpleNamespace, stored: str) -> None:
    """A wrong id on the chat gives the owner's default one."""
    foreign = _create(app, setup_script="alice's script", variables="TOKEN=abc")["id"]
    chat = _chat(app, _BOB, foreign if stored == "foreign" else "gone")

    loaded = environment_of_chat(app.engine, _BOB, chat)

    assert (loaded.id, loaded.username, loaded.setup_script, loaded.variables) == (
        default_environment_id(_BOB),
        _BOB,
        "",
        {},
    )


def test_a_user_has_a_limited_number_of_environments(app: SimpleNamespace) -> None:
    """One more than the limit is refused; an archived one makes room."""
    ids = [_create(app)["id"] for _ in range(ENVIRONMENTS_MAX)]

    refused = app.client.post(_PATH, json={"name": "Web"})
    app.client.post(f"{_PATH}/{ids[0]}/archive")

    assert (refused.status_code, refused.json()["code"]) == (409, "agent.environment.limit")
    assert app.client.post(_PATH, json={"name": "Web"}).status_code == 201


def _stored_ids(app: SimpleNamespace) -> set[str]:
    """Read the ids of all stored environments, archived ones too.

    Args:
        app: The served routes.

    Returns:
        The ids.
    """
    with Session(app.engine) as session:
        return set(session.scalars(select(ChatEnvironmentModel.id)))


def test_create_and_archive_in_a_loop_leaves_no_rows(app: SimpleNamespace) -> None:
    """An archived environment goes at the next create, but not one that a chat, a copy or a setup still needs."""
    kept = {name: _create(app, name=name)["id"] for name in ("chat", "copy", "setup")}
    _chat(app, _ALICE, kept["chat"])
    now = datetime.now(UTC).isoformat()
    _store_setup(app, kept["setup"], state="running", output="", key="k", token="claim", at=now)
    with Session(app.engine) as session:
        session.get_one(ChatEnvironmentModel, kept["copy"]).saved_copy = {"id": "c", "key": "k", "created_at": now}
        session.commit()
    app.user = _BOB
    other = _create(app)["id"]
    app.client.post(f"{_PATH}/{other}/archive")
    app.user = _ALICE
    for environment_id in kept.values():
        app.client.post(f"{_PATH}/{environment_id}/archive")

    for _ in range(3):
        assert app.client.post(f"{_PATH}/{_create(app)['id']}/archive").status_code == 204
    last = _create(app)["id"]

    defaults = {default_environment_id(_ALICE), default_environment_id(_BOB)}
    assert _stored_ids(app) == {*kept.values(), other, last, *defaults}


_ODD_VALUES = {
    "SIGNS": '$(touch x); `id` \\ "',
    "QUOTES": "it's 'so'",
    "LINES": "one\ntwo\n",
    "EMPTY": "",
    "EQUALS": "a=b=c",
    "HEBREW": "שלום",
    "SPACES": "  x  ",
}


def test_variables_reach_a_command_as_literal_text() -> None:
    """A value with shell signs is data in the command, and the values never show in the repr."""
    environment = ChatEnvironment("e", _ALICE, "Web", variables=_ODD_VALUES)
    code = "import json, os; print(json.dumps(dict(os.environ)))"
    command = environment.export_variables(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}")

    ran = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", command], capture_output=True, text=True, timeout=30, check=True
    )

    seen = json.loads(ran.stdout)
    assert {name: seen.get(name) for name in _ODD_VALUES} == _ODD_VALUES
    assert not [name for name in seen if name.startswith("SKYNET_VARIABLE")]
    assert "touch" not in repr(environment)
    assert ChatEnvironment("e", _ALICE, "Web").export_variables("env") == "env"


@pytest.mark.parametrize("sign", ["'", "a"])
def test_the_most_variables_fit_in_one_argument(sign: str) -> None:
    """Linux refuses an argument over 128 KB, and the provider quotes the command two times in one."""
    environment = ChatEnvironment("e", _ALICE, "Web", variables={"A": sign * (VARIABLES_MAX_BYTES - 2)})
    inner = f"/bin/bash -c {shlex.quote(environment.export_variables('env'))}"

    script, *_ = vercel._wrapper(inner, "0" * 32, sudo=False)

    assert len(script.encode()) < 64 * 1024


def _store_setup(app: SimpleNamespace, environment_id: str, **setup: Any) -> None:
    """Store the state of an environment's last setup.

    Args:
        app: The served routes.
        environment_id: The environment.
        **setup: The stored values.
    """
    with Session(app.engine) as session:
        session.get_one(ChatEnvironmentModel, environment_id).setup = setup
        session.commit()


class _HeldSetup:
    """Stands for the real setup: it claims the row, waits for the test, then stores a failure."""

    def __init__(self, app: SimpleNamespace, environment_id: str) -> None:
        """Remember the row.

        Args:
            app: The served routes.
            environment_id: The environment.
        """
        self.app, self.environment_id = app, environment_id
        self.calls: list[tuple[str, bool]] = []
        self.release, self.ended = threading.Event(), threading.Event()

    def __call__(self, _engine: Any, username: str, load: Callable[[], Any]) -> _HeldSetup:
        """Take the place of the factory.

        Args:
            _engine: The database.
            username: Who pays.
            load: Reads the environment.

        Returns:
            Itself.
        """
        self.username = username
        assert load().id == self.environment_id
        return self

    def prepare(self, *, again: bool, on_run: Callable[[], None]) -> None:
        """Run until the test releases it.

        Args:
            again: Whether a fresh copy is replaced.
            on_run: Called when the row shows the run.

        Raises:
            SetupFailedError: Always, after the release.
        """
        self.calls.append((self.username, again))
        now = datetime.now(UTC).isoformat()
        _store_setup(self.app, self.environment_id, state="running", output="", key="k", token="claim", at=now)
        on_run()
        self.release.wait(10)
        _store_setup(self.app, self.environment_id, state="failed", reason="exit 3", output="no pkg", key="k", at=now)
        self.ended.set()
        raise SetupFailedError("no pkg")


def test_a_setup_test_shows_the_run_and_then_its_output(app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer already shows the run, the caller pays, and no internal value leaves the server."""
    environment_id = _create(app, setup_script="exit 3")["id"]
    held = _HeldSetup(app, environment_id)
    monkeypatch.setattr(routes, "environment_setup", held)

    started = app.client.post(f"{_PATH}/{environment_id}/setup")
    second = app.client.post(f"{_PATH}/{environment_id}/setup")
    held.release.set()
    assert held.ended.wait(10)
    listed = app.client.get(_PATH).json()["environments"]

    assert (started.status_code, started.json()["setup"]["state"]) == (202, "running")
    assert (second.status_code, second.json()["code"]) == (409, "agent.environment.setup_running")
    assert held.calls == [(_ALICE, True)]
    setup = next(item["setup"] for item in listed if item["id"] == environment_id)
    assert (setup["state"], setup["reason"], setup["output"]) == ("failed", "exit 3", "no pkg")
    assert set(setup) == {"state", "reason", "output", "at"}


def test_a_setup_test_shows_a_slow_image_and_then_its_failure(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run shows while the image is built, no second one starts, and a bad image is not a success."""
    environment_id = _create(app, setup_script="echo", image="no.example/image")["id"]
    release = threading.Event()

    def build(*_: Any) -> None:
        """Take long, then fail like a registry that has no such image."""
        release.wait(10)
        raise WorkspaceError("The image was not found.")

    monkeypatch.setattr(chat_environment_setup.ChatBoxImages, "resolve", build)

    started = app.client.post(f"{_PATH}/{environment_id}/setup")
    second = app.client.post(f"{_PATH}/{environment_id}/setup")
    release.set()
    for thread in threading.enumerate():
        if thread.name == "chat-environment-setup":
            thread.join(10)
    listed = app.client.get(_PATH).json()["environments"]

    assert (started.status_code, (started.json()["setup"] or {}).get("state")) == (202, "running")
    assert (second.status_code, second.json().get("code")) == (409, "agent.environment.setup_running")
    setup = next(item["setup"] for item in listed if item["id"] == environment_id)
    assert (setup["state"], setup["reason"]) == ("stopped", "The image was not found.")


@pytest.mark.parametrize(
    ("caller", "script", "status", "code"),
    [
        (_ALICE, " \n", 409, "agent.environment.setup_empty"),
        (_BOB, "echo", 404, "agent.environment.not_found"),
    ],
)
def test_a_setup_test_that_must_not_start(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caller: str, script: str, status: int, code: str
) -> None:
    """An empty script and another user's environment start nothing."""
    environment_id = _create(app, setup_script=script)["id"]
    held = _HeldSetup(app, environment_id)
    monkeypatch.setattr(routes, "environment_setup", held)
    app.user = caller

    response = app.client.post(f"{_PATH}/{environment_id}/setup")

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert held.calls == []


def test_a_lost_backends_setup_shows_as_stopped(app: SimpleNamespace) -> None:
    """The list never shows a run that nobody does any more."""
    environment_id = _create(app, setup_script="echo")["id"]
    old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    _store_setup(app, environment_id, state="running", output="", key="k", token="claim", at=old)

    listed = app.client.get(_PATH).json()["environments"]

    assert next(item["setup"]["state"] for item in listed if item["id"] == environment_id) == "stopped"


@pytest.mark.parametrize(
    ("change", "ends"),
    [
        ({"setup_script": "echo two"}, True),
        ({"allowed_hosts": ["a.example"]}, True),
        ({"allowed_hosts": ["b.example", "a.example"]}, False),
        ({"image": "python:3.14"}, True),
        ({"dockerfile": "FROM python:3.14"}, True),
        ({"name": "other"}, False),
        ({"variables": "A=1"}, False),
        ({}, False),
    ],
)
def test_an_edit_that_makes_the_copy_useless_ends_its_charge(
    app: SimpleNamespace, change: dict[str, Any], ends: bool
) -> None:
    """The user pays for a saved copy only while a chat can start from it."""
    values = {"name": "one", "setup_script": "echo one", "allowed_hosts": ["a.example", "b.example"]}
    environment_id = _create(app, **values)["id"]
    now = datetime.now(UTC)
    copy = {"id": "copy", "key": "k", "created_at": (now - timedelta(hours=1)).isoformat()}
    with Session(app.engine) as session:
        session.get_one(ChatEnvironmentModel, environment_id).saved_copy = copy
        session.commit()

    for _ in range(2):
        shown = app.client.put(f"{_PATH}/{environment_id}", json={"variables": "", **values, **change})
        assert shown.status_code == 200, shown.text

    assert (shown.json()["saved_at"] is None) == ends
    with Session(app.engine) as session:
        stored = session.get_one(ChatEnvironmentModel, environment_id).saved_copy
    assert {**(stored or {}), "ended": None} == {**copy, "ended": None}
    assert ("ended" in (stored or {})) == ends
    if ends:
        assert timedelta(0) <= datetime.fromisoformat((stored or {})["ended"]) - now < timedelta(minutes=1)


def test_the_sweeper_deletes_only_copies_whose_paid_time_is_over(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy is stored for as long as its owner paid, and no longer."""
    now = datetime.now(UTC)
    ids = [_create(app, name=name)["id"] for name in ("old", "new")]
    with Session(app.engine) as session:
        for environment_id, age in zip(ids, (COPY_LIFE, timedelta(hours=1)), strict=True):
            session.get_one(ChatEnvironmentModel, environment_id).saved_copy = {
                "id": f"copy-{environment_id}",
                "key": "k",
                "created_at": (now - age).isoformat(),
            }
        session.commit()
    dropped: list[str] = []
    monkeypatch.setattr(
        chat_storage_hold, "VercelSnapshots", lambda: SimpleNamespace(drop=lambda c: dropped.append(c["id"]) or True)
    )
    monkeypatch.setattr(observability, "settle_lost_holds", lambda *_args, **_options: 0)
    monkeypatch.setattr(observability, "VercelSessionUsageClient", lambda *_: None)
    monkeypatch.setattr(settings, "openrouter_api_key", None)
    monkeypatch.setattr(settings, "vercel_token", SecretStr("test"))
    monkeypatch.setattr(settings, "vercel_team_id", "test")

    observability.OrphanRecoverySweeper(SimpleNamespace(engine=app.engine))._reconcile_sandbox_usage(app.engine)

    assert dropped == [f"copy-{ids[0]}"]
    with Session(app.engine) as session:
        assert session.get_one(ChatEnvironmentModel, ids[0]).saved_copy is None
        assert session.get_one(ChatEnvironmentModel, ids[1]).saved_copy is not None


def _network(environment: dict[str, Any]) -> tuple[Any, ...]:
    """Read the network settings of an environment.

    Args:
        environment: A response body.

    Returns:
        The level, the package setting and the hosts.
    """
    return environment["network_level"], environment["allow_package_managers"], environment["allowed_hosts"]


def test_a_new_environment_gets_the_default_network_level(app: SimpleNamespace) -> None:
    """The unsaved default environment and a new one start at the same level."""
    (default,) = app.client.get(_PATH).json()["environments"]

    assert _network(default) == _network(_create(app)) == (DEFAULT_NETWORK_LEVEL, True, [])


def test_a_save_without_a_level_keeps_the_level(app: SimpleNamespace) -> None:
    """A tab from before the levels cannot open or close the network."""
    environment_id = _create(app, network_level="none", allow_package_managers=False)["id"]

    kept = app.client.put(f"{_PATH}/{environment_id}", json={"name": "New", "allowed_hosts": ["a.example.com"]}).json()
    changed = app.client.put(f"{_PATH}/{environment_id}", json={"name": "New", "network_level": "full"}).json()

    assert _network(kept) == ("none", False, ["a.example.com"])
    assert _network(changed) == ("full", False, [])


@pytest.mark.parametrize("host", ["169.254.169.254", "localhost", "db.internal", "*", "a.example.com:22"])
def test_the_list_takes_no_private_host(app: SimpleNamespace, host: str) -> None:
    """The same check covers the editor and the card of the agent."""
    response = app.client.post(_PATH, json={"name": "Web", "allowed_hosts": [host]})

    assert (response.status_code, response.json()["code"]) == (422, "agent.environment.host_invalid")


def test_a_level_that_does_not_exist_is_refused(app: SimpleNamespace) -> None:
    """Only the three levels are stored."""
    assert app.client.post(_PATH, json={"name": "Web", "network_level": "open"}).status_code == 422


def test_the_key_of_a_saved_copy_follows_the_network() -> None:
    """A setup can download other things at another level; an environment from before keeps its copy."""
    hosts = ("b.example.com", "a.example.com")
    old = hashlib.sha256(json.dumps(["echo", sorted(hosts), "base"]).encode()).hexdigest()
    keys = [
        ChatEnvironment(
            "1", _ALICE, "Web", "echo", allowed_hosts=hosts, network_level=level, allow_package_managers=packages
        ).copy_key("base")
        for level, packages in (("limited", False), ("limited", True), ("full", False), ("none", False))
    ]

    assert keys[0] == old
    assert len(set(keys)) == 4
