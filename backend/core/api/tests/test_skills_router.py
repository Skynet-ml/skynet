"""Tests for the account skills of the web chat: upload checks, limits and ownership (SKY-1404)."""

from __future__ import annotations

import io
import json
import tarfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool, StaticPool

from ...service_gateway.agents import web_skills
from ...service_gateway.agents.web_skills import (
    account_skills,
    exported_files,
    has_skill_files,
    load_account_skill,
    skill_archives,
)
from ...storage.account_files import SKILL_PREFIX, account_store, read_skill_archive
from ...storage.models import Base, UserModel
from ...storage.remote import RemoteDBJobStore
from .. import rate_limit
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import skills as routes
from ..routers.skills import create_skills_router

_ALICE = "alice@example.com"
_BOB = "bob@example.com"
_PATH = "/agent/skills"
_TEXT = b"---\nname: greet\ndescription: Say hello\n---\nSay hello to $ARGUMENTS.\n"


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Serve the routes over an in-memory database, with a caller that a test can change.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.

    Yields:
        ``client``, ``engine``, ``user`` (the caller) and ``quota`` (the bytes that the caller can store).
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    server = FastAPI()
    state = SimpleNamespace(engine=engine, user=_ALICE, quota=10**9)
    monkeypatch.setattr(rate_limit.RateLimiter, "enforce", lambda *_args, **_kwargs: None)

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

    store = SimpleNamespace(
        engine=engine,
        get_effective_user_storage_quota=lambda _username, connection: state.quota,
        compute_user_storage=lambda _username, connection: SimpleNamespace(total=0),
    )
    server.include_router(create_skills_router(job_store=store))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=state.user, role="user", groups=()
    )
    state.client = TestClient(server)
    yield state
    engine.dispose()


def _upload(app: SimpleNamespace, *files: tuple[str, bytes]) -> Response:
    """Upload files for the current caller.

    Args:
        app: The served routes.
        *files: The relative paths with their bytes.

    Returns:
        The response.
    """
    return app.client.post(
        _PATH,
        data={"paths": json.dumps([path for path, _data in files])},
        files=[("files", ("file", data)) for _path, data in files],
    )


def _add(app: SimpleNamespace, name: str = "greet", text: bytes = _TEXT) -> dict[str, Any]:
    """Add a skill with one script.

    Args:
        app: The served routes.
        name: The skill's folder.
        text: Its ``SKILL.md``.

    Returns:
        The response body.
    """
    response = _upload(app, (f"{name}/SKILL.md", text), (f"{name}/scripts/run.sh", b"#!/bin/sh\necho hi\n"))
    assert response.status_code == 201, response.text
    return response.json()


class _OneConnectionStore(RemoteDBJobStore):
    """The real quota queries on a pool that has only one connection."""

    def __init__(self, path: Path) -> None:
        """Create the tables in a database file.

        Args:
            path: The file.
        """
        self._engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False},
            poolclass=QueuePool,
            pool_size=1,
            max_overflow=0,
            pool_timeout=0.2,
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def test_an_upload_checks_the_quota_on_its_own_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An upload that holds the lock needs no second connection, which the waiting uploads could keep."""
    monkeypatch.setattr(rate_limit.RateLimiter, "enforce", lambda *_args, **_kwargs: None)
    store = _OneConnectionStore(tmp_path / "db.sqlite")
    store.set_user_storage_quota_override(_ALICE, 10_000)
    server = FastAPI()
    server.include_router(create_skills_router(job_store=store))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_ALICE, role="user", groups=()
    )
    app = SimpleNamespace(client=TestClient(server))
    added = _upload(app, ("greet/SKILL.md", _TEXT))
    assert added.status_code == 201, added.text
    digest = web_skills.read_upload([("greet/SKILL.md", _TEXT)]).digest
    changed = app.client.put(
        f"{_PATH}/{added.json()['id']}?digest={digest}",
        data={"paths": json.dumps(["greet/SKILL.md"])},
        files=[("files", ("file", _TEXT + b"More text. " * 90))],
    )
    assert changed.status_code == 200, changed.text
    store.set_user_storage_quota_override(_ALICE, 1)
    refused = _upload(app, ("other/SKILL.md", _TEXT))
    assert refused.status_code == 409, refused.text
    store.engine.dispose()


def test_a_folder_upload_is_listed_switched_and_deleted(app: SimpleNamespace) -> None:
    """The user adds a folder, sees it, turns it off and on, and deletes it."""
    added = _add(app)

    assert (added["name"], added["description"], added["enabled"], added["listed"]) == (
        "greet",
        "Say hello",
        True,
        True,
    )
    assert (added["file_count"], added["byte_size"]) == (2, len(_TEXT) + 18)
    assert app.client.get(_PATH).json() == {"skills": [added]}

    off = app.client.patch(f"{_PATH}/{added['id']}", json={"enabled": False})
    assert off.json() == {**added, "enabled": False}
    assert account_skills(app.engine, _ALICE) == []
    app.client.patch(f"{_PATH}/{added['id']}", json={"enabled": True})
    assert [skill.name for skill in account_skills(app.engine, _ALICE)] == ["greet"]

    assert app.client.delete(f"{_PATH}/{added['id']}").status_code == 204
    assert app.client.get(_PATH).json() == {"skills": []}


def test_the_archive_holds_the_files_and_the_mode_of_a_script(app: SimpleNamespace) -> None:
    """The backend packs regular files itself, so no client sets a mode, an owner or a link."""
    _add(app)

    stored = read_skill_archive(app.engine)
    assert stored is not None
    archive = stored[1]
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as packed:
        entries = [(entry.name, entry.mode, entry.isreg(), entry.uid) for entry in packed]
    assert entries == [("SKILL.md", 0o644, True, 0), ("scripts/run.sh", 0o755, True, 0)]


def test_a_lone_file_takes_its_name_from_the_frontmatter(app: SimpleNamespace) -> None:
    """A ``SKILL.md`` without a folder needs a name of its own."""
    assert _upload(app, ("SKILL.md", _TEXT)).json()["name"] == "greet"

    refused = _upload(app, ("SKILL.md", b"No frontmatter."))
    assert (refused.status_code, refused.json()["code"]) == (422, "agent.skill.name_refused")


def test_hebrew_names_and_descriptions_stay_exact(app: SimpleNamespace) -> None:
    """A Hebrew folder, file and description come back as the user wrote them, on one line."""
    text = "---\ndescription: |\n  כותב סיכום\n  של פגישה\n---\nכתוב סיכום.".encode()
    added = _upload(app, ("סיכום פגישה/SKILL.md", text), ("סיכום פגישה/תבנית.md", "שלום".encode()))

    assert added.status_code == 201, added.text
    assert (added.json()["name"], added.json()["description"]) == ("סיכום פגישה", "כותב סיכום של פגישה")
    stored = read_skill_archive(app.engine)
    assert stored is not None
    archive = stored[1]
    assert exported_files(archive)[1] == {"path": "תבנית.md", "text": "שלום"}


@pytest.mark.parametrize(
    "path",
    [
        "s/../../etc/passwd",
        "s/./a",
        "/etc/passwd",
        "s//a",
        "s/",
        "s\\..\\a",
        "s/a\nb",
        "s/a\x00b",
        "s/a\u2028b",
        "s/a\ud800",
        "s/skill.md",
        "s/SKILL.md",
        "s/SKILL.md/a",
        "s/ſkill.md",
        "S/a",
        # The Mac app does not look at these names, so a file with one would hide from the user (SKY-1407).
        "s/.git/hooks/pre-commit",
        "s/a/.GIT/config",
        "s/.git",
        "s/.g\u200cit/config",
        "s/__MACOSX/a",
        "s/__PyCache__/a.pyc",
        "s/a/.ds_store",
        pytest.param("s/" + "a" * 256, id="long name"),
        "s/" + "/".join("a" * 17),
        pytest.param("s/" + "/".join(["b" * 200] * 3), id="long path"),
    ],
)
def test_a_path_that_a_skill_cannot_hold_is_refused(app: SimpleNamespace, path: str) -> None:
    """A path that leaves the folder, meets another one, or fits no system, stops the whole upload."""
    response = _upload(app, ("s/SKILL.md", _TEXT), (path, b"x"))

    assert (response.status_code, response.json().get("code")) == (422, "agent.skill.file_refused")
    assert app.client.get(_PATH).json() == {"skills": []}


def test_two_spellings_of_one_letter_are_one_path(app: SimpleNamespace) -> None:
    """A Mac sends decomposed letters, so the same name in both forms collides."""
    response = _upload(app, ("s/SKILL.md", _TEXT), ("s/caf\u00e9", b"1"), ("s/cafe\u0301", b"2"))

    assert response.json()["code"] == "agent.skill.file_refused"


@pytest.mark.parametrize(
    "name", [".ssh", "-rf", "a$b", "a\u202eb", pytest.param("a" * 65, id="long"), "a\u200bb", "%", " a", "a:b"]
)
def test_a_folder_name_that_is_not_a_skill_name_is_refused(app: SimpleNamespace, name: str) -> None:
    """A name with a hidden, control or shell character does not reach the prompt."""
    response = _upload(app, (f"{name}/SKILL.md", _TEXT))

    if name == " a":
        assert response.json()["name"] == "a"
    else:
        assert (response.status_code, response.json()["code"]) == (422, "agent.skill.name_refused")


@pytest.mark.parametrize(
    "files",
    [
        [("s/readme.md", b"x")],
        [("a/SKILL.md", _TEXT), ("b/SKILL.md", _TEXT)],
        [("s/SKILL.md", b"\xff\xfe")],
        [("s/SKILL.md", b"a\x00b")],
        [("s/SKILL.md", b"a" * 1_000_001)],
    ],
)
def test_an_upload_without_one_usable_skill_file_is_refused(
    app: SimpleNamespace, files: list[tuple[str, bytes]]
) -> None:
    """No, two, binary or too long skill files are not a skill."""
    response = _upload(app, *files)

    assert (response.status_code, response.json()["code"]) == (422, "agent.skill.no_skill_file")


def test_the_size_limit_stops_the_body_while_it_arrives(app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A declared, an undeclared and a lying length all stop at the limit, before the check of the files."""
    monkeypatch.setattr(routes, "_BODY_BYTES_MAX", 5000)
    monkeypatch.setattr(routes, "read_upload", lambda _files: pytest.fail("The body was read."))
    sent = 0

    def chunks() -> Iterator[bytes]:
        """Send a body without a declared length.

        Yields:
            The parts.
        """
        nonlocal sent
        yield b'--x\r\nContent-Disposition: form-data; name="files"; filename="a"\r\n\r\n'
        for _ in range(20):
            sent += 1000
            yield b"a" * 1000

    declared = _upload(app, ("s/SKILL.md", b"a" * 6000))
    streamed = app.client.post(_PATH, content=chunks(), headers={"content-type": "multipart/form-data; boundary=x"})

    assert (declared.status_code, declared.json()["code"]) == (413, "agent.skill.too_large")
    assert (streamed.status_code, streamed.json()["code"]) == (413, "agent.skill.too_large")


def test_the_limits_of_a_skill(app: SimpleNamespace) -> None:
    """A skill has at most 200 files and 5 MB."""
    many = _upload(app, *((f"s/{number}", b"") for number in range(201)))
    large = _upload(app, ("s/SKILL.md", _TEXT), ("s/big", b"a" * (5 * 1024 * 1024)))

    assert (many.status_code, many.json()) == (422, {"code": "agent.skill.too_many_files", "params": {"limit": 200}})
    assert (large.status_code, large.json()["code"]) == (413, "agent.skill.too_large")


def test_only_the_storage_limits_an_account(app: SimpleNamespace) -> None:
    """An account can hold more than the former 50 skills, until its storage is full."""
    for number in range(51):
        _add(app, f"s{number}")
    app.quota = 10
    refused = _upload(app, ("b/SKILL.md", _TEXT))
    assert (refused.status_code, refused.json()["code"]) == (409, "user.storage.quota_exceeded")
    app.quota = 10**9
    app.user = _BOB
    _add(app, "a")


@pytest.mark.parametrize("name", ["greet", "GREET"])
def test_a_second_skill_of_one_name_is_refused(app: SimpleNamespace, name: str) -> None:
    """Names compare without case, so a Mac can hold both skills later."""
    _add(app)

    response = _upload(app, (f"{name}/SKILL.md", _TEXT))
    assert (response.status_code, response.json()["code"]) == (409, "agent.skill.name_taken")


@pytest.mark.parametrize("paths", [None, "", "{}", "[1]", "[]", '["a","b"]', pytest.param("[" * 100_000, id="deep")])
def test_a_body_of_another_form_is_refused(app: SimpleNamespace, paths: str | None) -> None:
    """A paths field that does not match the files is no server error."""
    response = app.client.post(
        _PATH, data={} if paths is None else {"paths": paths}, files=[("files", ("SKILL.md", _TEXT))]
    )

    assert response.status_code == 422


def test_hostile_frontmatter_costs_no_time_and_still_stores_a_skill(app: SimpleNamespace) -> None:
    """The shared reader refuses frontmatter with aliases, and only a hiding field in it hides the skill."""
    text = b"---\na: &a [x, x]\nb: [*a, *a]\n%s---\nBody"

    assert _add(app, "shown", text % b"")["listed"] is True
    assert _add(app, "hidden", text % b"disable-model-invocation: true\n")["listed"] is False


def test_users_cannot_reach_each_others_skills(app: SimpleNamespace) -> None:
    """Another user's id gives nothing: not in the routes, not in a chat, not in a sandbox."""
    mine = _add(app)
    (skill,) = account_skills(app.engine, _ALICE)
    key = web_skills.account_skill_key(skill)
    assert key is not None

    app.user = _BOB
    assert app.client.get(_PATH).json() == {"skills": []}
    for response in (
        app.client.patch(f"{_PATH}/{mine['id']}", json={"enabled": False}),
        app.client.delete(f"{_PATH}/{mine['id']}"),
    ):
        assert (response.status_code, response.json()["code"]) == (404, "agent.skill.not_found")
    assert account_skills(app.engine, _BOB) == []
    assert not has_skill_files(app.engine, _BOB)
    assert load_account_skill(app.engine, _BOB, skill) is None
    live, archives = skill_archives(app.engine, _BOB, {key}, set())
    assert (live, list(archives)) == (set(), [])

    loaded = load_account_skill(app.engine, _ALICE, skill)
    assert loaded is not None
    assert "Say hello to" in loaded.body
    live, archives = skill_archives(app.engine, _ALICE, {key}, set())
    assert (live, [name for name, _data in archives]) == ({key}, [key])
    app.user = _ALICE
    assert app.client.get(_PATH).json() == {"skills": [mine]}


def test_a_skill_that_is_off_or_deleted_does_not_load(app: SimpleNamespace) -> None:
    """A skill that the user turns off after a turn started does not load in that turn."""
    mine = _add(app)
    (skill,) = account_skills(app.engine, _ALICE)
    key = web_skills.account_skill_key(skill)
    assert key is not None

    app.client.patch(f"{_PATH}/{mine['id']}", json={"enabled": False})
    assert load_account_skill(app.engine, _ALICE, skill) is None
    assert skill_archives(app.engine, _ALICE, {key}, set())[0] == set()
    assert not has_skill_files(app.engine, _ALICE)
    app.client.delete(f"{_PATH}/{mine['id']}")
    assert load_account_skill(app.engine, _ALICE, skill) is None


def test_sync_state_lists_skills_and_deletions_of_the_caller_only(app: SimpleNamespace) -> None:
    """The Mac sync reads its own account's skills and deletions, and an id that is not the email (SKY-1407)."""
    kept = _add(app)
    gone = _add(app, "gone")
    assert app.client.delete(f"{_PATH}/{gone['id']}").status_code == 204
    answer = app.client.get(f"{_PATH}/sync")
    state = answer.json()
    assert answer.headers["cache-control"] == "no-store"
    assert [(row["id"], row["name"]) for row in state["skills"]] == [(kept["id"], "greet")]
    assert [row["skill_id"] for row in state["deletions"]] == [gone["id"]]
    assert _ALICE not in answer.text
    app.user = _BOB
    other = app.client.get(f"{_PATH}/sync").json()
    assert other["skills"] == []
    assert other["deletions"] == []
    assert other["account"] != state["account"]


def test_an_account_made_again_is_another_one(app: SimpleNamespace) -> None:
    """The Mac's pairs are about the old account. The empty new one would read as a deletion of each skill."""
    seen = set()
    with Session(app.engine) as session:
        user = UserModel(email=_ALICE, name="Alice", password_hash="x")
        session.add(user)
        for year in (2025, 2026):
            user.created_at = datetime(year, 1, 1, tzinfo=UTC)
            session.commit()
            seen.add(app.client.get(f"{_PATH}/sync").json()["account"])
    assert len(seen) == 2


def test_files_replace_and_delete_need_the_owner_and_the_expected_version(app: SimpleNamespace) -> None:
    """A change with an old digest is refused, and another account gets 404 for every route."""
    path = f"{_PATH}/{_add(app)['id']}"
    digest = app.client.get(f"{path}/files").json()["digest"]
    new = {
        "data": {"paths": json.dumps(["greet/SKILL.md"])},
        "files": [("files", ("file", _TEXT + b"More.\n"))],
    }
    app.user = _BOB
    assert app.client.get(f"{path}/files").status_code == 404
    assert app.client.put(path, params={"digest": digest}, **new).status_code == 404
    assert app.client.delete(path, params={"digest": digest}).status_code == 404
    app.user = _ALICE
    app.client.patch(path, json={"enabled": False})
    changed = app.client.put(path, params={"digest": digest}, **new)
    assert changed.status_code == 200
    assert changed.json()["enabled"] is False
    files = app.client.get(f"{path}/files").json()
    assert [file["path"] for file in files["files"]] == ["SKILL.md"]
    assert files["digest"] != digest
    for answer in (
        app.client.put(path, params={"digest": digest}, **new),
        app.client.delete(path, params={"digest": digest}),
    ):
        assert (answer.status_code, answer.json()["code"]) == (409, "agent.skill.changed")
    assert app.client.delete(path, params={"digest": files["digest"]}).status_code == 204


def test_an_upload_for_another_account_is_refused(app: SimpleNamespace) -> None:
    """A Mac that changed its account during a sync does not add a skill to the new one."""
    account = app.client.get(f"{_PATH}/sync").json()["account"]
    app.user = _BOB
    answer = app.client.post(
        _PATH,
        params={"account": account},
        data={"paths": json.dumps(["greet/SKILL.md"])},
        files=[("files", ("file", _TEXT))],
    )
    assert answer.status_code == 409
    assert app.client.get(_PATH).json()["skills"] == []


def test_a_skill_whose_stored_files_are_missing_answers_404(app: SimpleNamespace) -> None:
    """The code differs from the one of a deleted skill, the list still has the skill, and an upload repairs it."""
    path = f"{_PATH}/{_add(app)['id']}"
    digest = app.client.get(f"{path}/files").json()["digest"]
    for key in account_store().list(SKILL_PREFIX):
        account_store().delete(key)
    answer = app.client.get(f"{path}/files")
    assert (answer.status_code, answer.json()["code"]) == (404, "agent.skill.files_missing")
    assert [skill["name"] for skill in app.client.get(_PATH).json()["skills"]] == ["greet"]
    changed = app.client.put(
        path,
        params={"digest": digest},
        data={"paths": json.dumps(["greet/SKILL.md"])},
        files=[("files", ("file", _TEXT + b"More.\n"))],
    )
    assert changed.status_code == 200, changed.text
    assert app.client.get(f"{path}/files").status_code == 200
