"""Tests for the two-way skills sync between the Mac app and the account (SKY-1407).

The real skill routes of the server run over their own in-memory database,
behind the fake hosted link server. The skills folder of each fake Mac is a
temporary folder, so no test reads or writes the real ``~/.claude/skills``.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import NAMESPACE_URL, uuid5

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...api import rate_limit
from ...api.auth import AuthenticatedUser, get_authenticated_user
from ...api.errors import DomainError
from ...api.routers.local_hosted_link import SkillsSyncUpdate, create_local_hosted_link_router
from ...api.routers.skills import create_skills_router
from ...config import settings
from ...service_gateway.agents import web_skills
from ...storage import account_files
from ...storage.models import AccountSkillDeletionModel, AccountSkillModel, Base
from ...storage.object_store import LocalObjectStore
from ...tests.windows_paths import make_junction, on_windows
from .. import hosted_link, skills_sync
from ..installed_plugins import InstalledPlugin, PluginServer
from .fake_hosted import FakeHosted
from .test_hosted_link import _USER, _link
from .test_hosted_link import hosted as hosted

_HOUR = 3600.0


def _text(body: str) -> bytes:
    """Return a ``SKILL.md``.

    Args:
        body: The instructions.

    Returns:
        The file's bytes.
    """
    return f"---\ndescription: A test skill\n---\n{body}\n".encode()


# The answer of a sync that is off, without a kept copy.
_OFF = {"on": False, "copies": [], "copies_hidden": False}


def _set_time(path: Path, age: float) -> None:
    """Set the time of the last change.

    Args:
        path: The file or the folder.
        age: How many seconds ago the change was.
    """
    moment = time.time() - age
    os.utime(path, (moment, moment))


def _link_id(config: str) -> str:
    """Name the link of a fake Mac.

    Args:
        config: Its configuration folder.

    Returns:
        The id.
    """
    return f"dl_{uuid5(NAMESPACE_URL, config)}"


class Web:
    """The account on the server, as the web app sees it."""

    def __init__(self) -> None:
        """Serve the real skill routes over an empty database."""
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.user = "dana@example.test"
        # The link of the Mac whose request runs now; ``None`` is the web session.
        self.link: str | None = None
        self.calls: list[tuple[str, str]] = []
        self.before: Callable[[str, str], None] = lambda _method, _path: None
        self.quota = 10**9
        server = FastAPI()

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
            engine=self.engine,
            get_effective_user_storage_quota=lambda _username, connection: self.quota,
            compute_user_storage=lambda _username, connection: SimpleNamespace(total=self.stored()),
        )
        server.include_router(create_skills_router(job_store=store))
        server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username=self.user, role="user", groups=(), desktop=self.link is not None, link_id=self.link
        )
        self.client = TestClient(server, raise_server_exceptions=False)

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer a request of a Mac.

        Args:
            request: The request.

        Returns:
            The answer of the real route.
        """
        self.calls.append((request.method, request.url.path))
        self.before(request.method, request.url.path)
        # Each fake Mac has its own configuration folder, so the folder can name its link.
        self.link = _link_id(os.environ["CLAUDE_CONFIG_DIR"])
        try:
            answer = self.client.request(
                request.method,
                request.url.raw_path.decode(),
                content=request.read(),
                headers={k: v for k, v in request.headers.items() if k in {"content-type", "authorization"}},
            )
        finally:
            self.link = None
        return httpx.Response(answer.status_code, content=answer.content, headers={"content-type": "application/json"})

    def stored(self) -> int:
        """Count the storage that the skills of the account use.

        Returns:
            The bytes.
        """
        with Session(self.engine) as session:
            sizes = session.scalars(select(AccountSkillModel.byte_size).where(AccountSkillModel.username == self.user))
            return sum(sizes)

    def skills(self) -> dict[str, dict[str, bytes]]:
        """Read the skills of the account.

        Returns:
            The files of each skill by its name.
        """
        with Session(self.engine) as session:
            rows = session.scalars(select(AccountSkillModel).where(AccountSkillModel.username == self.user)).all()
            return {
                row.name: {
                    file["path"]: file["text"].encode() if "text" in file else b""
                    for file in web_skills.exported_files(account_files.account_store().get(cast(str, row.storage_key)))
                }
                for row in rows
            }

    def _id(self, name: str) -> tuple[str, str]:
        """Find a skill.

        Args:
            name: The skill's name.

        Returns:
            Its id and its digest.
        """
        with Session(self.engine) as session:
            row = session.scalars(
                select(AccountSkillModel).where(AccountSkillModel.name == name, AccountSkillModel.username == self.user)
            ).one()
            return row.id, row.digest

    def put(
        self,
        name: str,
        body: str,
        *,
        age: float = 0.0,
        extra: dict[str, bytes] | None = None,
        writer: str = "web",
    ) -> None:
        """Add a skill or replace its files.

        Args:
            name: The skill's name.
            body: The instructions.
            age: How many seconds ago the change was.
            extra: More files.
            writer: What the server stores as the writer.
        """
        files = [(f"{name}/SKILL.md", _text(body)), *((f"{name}/{k}", v) for k, v in (extra or {}).items())]
        skill = web_skills.read_upload(files)
        if name in self.skills():
            web_skills.replace_skill(self.engine, self.user, *self._id(name), skill, written_by=writer)
        else:
            web_skills.store_skill(self.engine, self.user, skill, written_by=writer)
        with Session(self.engine) as session, session.begin():
            session.execute(
                update(AccountSkillModel)
                .where(AccountSkillModel.id == self._id(name)[0])
                .values(updated_at=datetime.now(UTC) - timedelta(seconds=age))
            )

    def delete(self, name: str, *, age: float = 0.0) -> None:
        """Delete a skill, as the web settings do.

        Args:
            name: The skill's name.
            age: How many seconds ago the deletion was.
        """
        skill_id = self._id(name)[0]
        assert self.client.delete(f"/agent/skills/{skill_id}").status_code == 204
        with Session(self.engine) as session, session.begin():
            session.execute(
                update(AccountSkillDeletionModel)
                .where(AccountSkillDeletionModel.skill_id == skill_id)
                .values(deleted_at=datetime.now(UTC) - timedelta(seconds=age))
            )


class Mac:
    """One Mac with its own folders and its own local database."""

    def __init__(self, folder: Path, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch) -> None:
        """Link a Mac to the account.

        Args:
            folder: A temporary folder.
            hosted: The fake link server.
            monkeypatch: Pytest's monkeypatch fixture.
        """
        self.config = folder / "claude"
        self.link = _link_id(str(self.config))
        self.root = self.config / "skills"
        self.root.mkdir(parents=True)
        self.state_dir = folder / "state"
        self.monkeypatch = monkeypatch
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        _link(self.engine, hosted)
        self.use()

    def use(self) -> None:
        """Make this Mac the one that runs."""
        self.monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(self.config))
        self.monkeypatch.setattr(settings, "local_state_dir", str(self.state_dir))

    def write(self, name: str, body: str, *, age: float = 0.0, extra: dict[str, bytes] | None = None) -> None:
        """Write a skill, as the user does.

        Args:
            name: The skill's folder.
            body: The instructions.
            age: How many seconds ago the change was.
            extra: More files.
        """
        folder = self.root / name
        for path, data in {"SKILL.md": _text(body), **(extra or {})}.items():
            file = folder / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
            _set_time(file, age)
        _set_time(folder, age)

    def remove(self, name: str, *, age: float = 0.0) -> None:
        """Delete a skill, as the user does.

        Args:
            name: The skill's folder.
            age: How many seconds ago the deletion was.
        """
        skills_sync.shutil.rmtree(self.root / name)
        _set_time(self.root, age)

    def skills(self) -> dict[str, dict[str, bytes]]:
        """Read the skills folder.

        Returns:
            The files of each folder by its name.
        """
        return {
            folder.name: {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
            for folder in self.root.iterdir()
        }

    def sync(self) -> dict[str, Any]:
        """Run one sync.

        Returns:
            The status after it.
        """
        self.use()
        skills_sync.sync_skills(self.engine, _USER)
        return self.status()

    def on(self, approved: Sequence[dict[str, str]] = ()) -> dict[str, Any]:
        """Turn the sync on and run it.

        Args:
            approved: The rows of ``waiting`` that the user approves.

        Returns:
            The status after it.
        """
        self.use()
        skills_sync.turn_on(self.engine, _USER, approved)
        return self.sync()

    def off(self) -> None:
        """Turn the sync off."""
        skills_sync.turn_off(self.engine, _USER)

    def approve_all(self, status: dict[str, Any]) -> dict[str, Any]:
        """Approve each skill that waits, and sync.

        Args:
            status: The status that shows them.

        Returns:
            The status after it.
        """
        assert status["waiting"]
        return self.on(status["waiting"])

    def status(self) -> dict[str, Any]:
        """Read the status.

        Returns:
            The status.
        """
        return skills_sync.status(self.engine, _USER)

    @contextmanager
    def edit_state(self) -> Generator[dict[str, Any]]:
        """Change the state file.

        Yields:
            The state.
        """
        path = self.state_dir / "skills-sync" / "state.json"
        state = json.loads(path.read_text())
        yield state
        path.write_text(json.dumps(state))

    def age_pairs(self, seconds: float) -> None:
        """Move the last sync into the past.

        Args:
            seconds: How long ago it was.
        """
        with self.edit_state() as state:
            for pair in state["pairs"].values():
                pair["seen"] -= seconds


@pytest.fixture
def web(hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Web]:
    """Put the real skill routes behind the fake link server.

    Args:
        hosted: The fake link server.
        tmp_path: A temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.

    Yields:
        The account.
    """
    monkeypatch.setattr(rate_limit.RateLimiter, "enforce", lambda *_args, **_kwargs: None)
    # The account is on another server, so its files are in no folder of a Mac.
    account_objects = LocalObjectStore(tmp_path / "account-objects")
    monkeypatch.setattr(account_files, "account_store", lambda: account_objects)
    account = Web()
    link = hosted.transport()

    def route(request: httpx.Request) -> httpx.Response:
        """Send a skill request to the routes and another one to the link server.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        if request.url.path.startswith("/agent/skills") and hosted.reachable:
            return account.handle(request)
        return link.handle_request(request)

    monkeypatch.setattr(hosted_link, "_TRANSPORT", httpx.MockTransport(route))
    skills_sync._seen_folders.clear()
    # No test reads the real plugins of this computer.
    monkeypatch.setattr(skills_sync.installed_plugins, "installed_plugins", list)
    yield account
    account.engine.dispose()


@pytest.fixture
def mac(web: Web, hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mac:
    """Link one Mac.

    Args:
        web: The account.
        hosted: The fake link server.
        tmp_path: A temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The Mac.
    """
    return Mac(tmp_path / "mac", hosted, monkeypatch)


def _shape(mac: Mac, web: Web) -> list[dict[str, bytes]]:
    """Return the instructions of both sides.

    Args:
        mac: The Mac.
        web: The account.

    Returns:
        The ``SKILL.md`` of each skill on the Mac and in the account.
    """
    return [{name: files["SKILL.md"] for name, files in side.items()} for side in (mac.skills(), web.skills())]


def _same(mac: Mac, web: Web, /, **bodies: str) -> None:
    """Check that both sides hold exactly these skills.

    Args:
        mac: The Mac.
        web: The account.
        **bodies: The instructions by the skill's name.
    """
    wanted = {name: _text(body) for name, body in bodies.items()}
    assert _shape(mac, web) == [wanted, wanted]


def test_off_by_default_and_silent(mac: Mac, web: Web) -> None:
    """A linked Mac syncs nothing, and calls nothing, until the user turns the sync on."""
    mac.write("greet", "hi")
    assert mac.sync() == _OFF
    assert web.calls == []
    assert web.skills() == {}


def test_first_sync_is_a_union_and_pairs_equal_skills(mac: Mac, web: Web) -> None:
    """The first sync adds what each side lacks and never makes a duplicate or a deletion."""
    mac.write("mine", "m")
    mac.write("both", "same")
    web.put("theirs", "t")
    web.put("both", "same")
    status = mac.on()
    _same(mac, web, mine="m", theirs="t", both="same")
    assert status["error"] is None
    assert status["synced_at"]
    assert status["copies"] == []


@pytest.mark.parametrize("side", ["mac", "web"])
def test_add_change_and_delete_reach_the_other_side(mac: Mac, web: Web, side: str) -> None:
    """Each kind of change goes over, in both directions, and a deleted skill stays deleted."""
    source: Any = mac if side == "mac" else web
    mac.on()
    source.put("greet", "one") if side == "web" else source.write("greet", "one")
    mac.sync()
    _same(mac, web, greet="one")
    source.put("greet", "two") if side == "web" else source.write("greet", "two")
    mac.sync()
    _same(mac, web, greet="two")
    source.delete("greet") if side == "web" else source.remove("greet")
    mac.sync()
    mac.sync()
    _same(mac, web)
    # The other side did not delete it, so the user can get it back.
    assert [copy["name"] for copy in mac.status()["copies"]] == ["greet"]


def test_idle_sync_only_reads_the_list(mac: Mac, web: Web) -> None:
    """A sync without a change makes one request."""
    mac.write("greet", "hi")
    mac.on()
    web.calls.clear()
    mac.sync()
    assert web.calls == [("GET", "/agent/skills/sync")]


@pytest.mark.parametrize("mac_newer", [True, False])
@pytest.mark.parametrize("paired", [True, False])
def test_conflict_keeps_the_newest_and_a_copy(mac: Mac, web: Web, mac_newer: bool, paired: bool) -> None:
    """The later edit stays on both sides, also at the first sync, and the user can restore the other one."""
    if paired:
        mac.write("greet", "base")
        mac.on()
        mac.age_pairs(3 * _HOUR)
    mac.write("greet", "from mac", age=_HOUR if mac_newer else 2 * _HOUR)
    web.put("greet", "from web", age=2 * _HOUR if mac_newer else _HOUR)
    status = mac.sync() if paired else mac.on()
    winner, loser = ("from mac", "from web") if mac_newer else ("from web", "from mac")
    _same(mac, web, greet=winner)
    [copy] = status["copies"]
    assert copy["side"] == ("web" if mac_newer else "mac")
    skills_sync.restore(mac.engine, _USER, copy["id"])
    status = mac.sync()
    _same(mac, web, greet=loser)
    assert len(status["copies"]) == 2


def test_a_restore_wins_with_a_slow_server(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time that an answer needs does not make the replaced version the later one."""
    mac.write("greet", "one")
    mac.on()
    mac.write("greet", "from mac", age=_HOUR)
    web.put("greet", "from web", age=2 * _HOUR)
    [copy] = mac.sync()["copies"]
    real = web.handle

    def handle(request: httpx.Request) -> httpx.Response:
        """Answer with a server time that is 30 seconds old on arrival.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        answer = real(request)
        if not request.url.path.endswith("/sync"):
            return answer
        body = answer.json()
        body["now"] = (datetime.fromisoformat(body["now"]) - timedelta(seconds=30)).isoformat()
        return httpx.Response(200, json=body)

    monkeypatch.setattr(web, "handle", handle)
    skills_sync.restore(mac.engine, _USER, copy["id"])
    mac.sync()
    _same(mac, web, greet="from web")


@pytest.mark.parametrize("edit_newer", [True, False])
@pytest.mark.parametrize("deleted_on", ["mac", "web"])
def test_delete_against_edit_the_later_action_wins(mac: Mac, web: Web, edit_newer: bool, deleted_on: str) -> None:
    """An edit after the deletion brings the skill back. An edit before it is kept as a copy.

    The Mac does not know when a folder was deleted, so there an edit on the web always stays.
    """
    mac.write("greet", "base")
    mac.on()
    mac.age_pairs(5 * _HOUR)
    edit, gone = (_HOUR, 2 * _HOUR) if edit_newer else (2 * _HOUR, _HOUR)
    if deleted_on == "mac":
        mac.remove("greet", age=gone)
        web.put("greet", "edited", age=edit)
    else:
        web.delete("greet", age=gone)
        mac.write("greet", "edited", age=edit)
    status = mac.sync()
    if edit_newer or deleted_on == "mac":
        _same(mac, web, greet="edited")
        return
    _same(mac, web)
    skills_sync.restore(mac.engine, _USER, status["copies"][0]["id"])
    mac.sync()
    _same(mac, web, greet="edited")


@pytest.mark.parametrize("shift", [-10 * _HOUR, 10 * _HOUR])
@pytest.mark.parametrize("mac_newer", [True, False])
def test_a_wrong_mac_clock_does_not_choose_the_winner(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, shift: float, mac_newer: bool
) -> None:
    """The times of the Mac are read with the difference between its clock and the server's."""
    mac.write("greet", "from mac", age=(_HOUR if mac_newer else 3 * _HOUR) - shift)
    web.put("greet", "from web", age=2 * _HOUR)
    real = time.time
    monkeypatch.setattr(skills_sync, "time", SimpleNamespace(time=lambda: real() + shift, monotonic=time.monotonic))
    mac.on()
    _same(mac, web, greet="from mac" if mac_newer else "from web")


def test_a_file_time_in_the_future_counts_as_now() -> None:
    """A file from the future does not win against a change that comes later."""
    local = skills_sync.LocalSkill("greet", digest="m", edited=9e9)
    hosted = skills_sync.HostedSkill("1", "greet", "w", 2_000.0, enabled=True, writer="web")
    assert skills_sync.decide(local, hosted, None, offset=0, now=1_000.0) == "pull"


def test_two_macs(mac: Mac, web: Web, hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changes and deletions go from one Mac to the other, and an old Mac does not bring a skill back."""
    mac.write("greet", "one")
    mac.on()
    other = Mac(tmp_path / "other", hosted, monkeypatch)
    other.approve_all(other.on())
    _same(other, web, greet="one")
    other.write("greet", "two")
    other.sync()
    mac.approve_all(mac.sync())
    _same(mac, web, greet="two")
    mac.remove("greet")
    mac.sync()
    other.sync()
    mac.sync()
    _same(mac, web)
    _same(other, web)


def _digest_here(name: str) -> str:
    """Read the digest of a skill on this Mac.

    Args:
        name: The skill's name.

    Returns:
        The digest.
    """
    return (skills_sync.local_skills() or {})[name].digest


def _asked(status: dict[str, Any]) -> list[dict[str, str]]:
    """Reduce the rows that wait to what an approval names.

    Args:
        status: The status.

    Returns:
        The name, the digest and the side of each row.
    """
    return [{name: row[name] for name in ("name", "digest", "side")} for row in status["waiting"]]


@pytest.mark.parametrize(
    ("writer", "source"), [("dl_another", "mac"), ("this", "this_mac"), ("api_token", "api_token"), ("", "unknown")]
)
@pytest.mark.parametrize("held", [True, False])
def test_a_waiting_row_says_where_it_came_from_and_what_it_replaces(
    mac: Mac, web: Web, writer: str, source: str, held: bool
) -> None:
    """The user must know the source, and if the version is new or changed. The kept copy says the same."""
    if held:
        mac.write("greet", "base")
    mac.on()
    mac.age_pairs(5 * _HOUR)
    web.put("greet", "planted", age=2 * _HOUR, writer=mac.link if writer == "this" else writer)
    [row] = mac.sync()["waiting"]
    mine = _digest_here("greet") if held else ""
    assert (row["id"], row["source"], row["replaces"]) == (web._id("greet")[0], source, mine)
    mac.write("greet", "mine", age=_HOUR)
    if not held:
        # Without a pair, an edit after the version of the web wins too.
        _set_time(mac.root / "greet" / "SKILL.md", _HOUR)
    [copy] = mac.sync()["copies"]
    mine = _digest_here("greet")
    assert (copy["source"], copy["trusted"], copy["replaces"]) == (source, False, mine)
    mac.remove("greet")
    assert mac.status()["copies"][0]["replaces"] == ""
    (mac.root / "greet").symlink_to(mac.config)
    assert mac.status()["copies"][0]["replaces"] is None


@pytest.mark.parametrize("kept", [False, True])
def test_the_files_of_a_version_can_be_read_before_the_approval(mac: Mac, web: Web, kept: bool) -> None:
    """The answer is the difference from this Mac, for the exact digest that the button approves."""
    mac.write("greet", "base", extra={"same.md": b"same", "old.sh": b"old", "run.sh": b"#!/bin/sh\nls\n"})
    (mac.root / "greet" / "run.sh").chmod(0o644 if kept else 0o755)
    mac.on()
    mac.age_pairs(5 * _HOUR)
    hidden = "a\u202eb\u2066c\u200bd\U000e0041e\x1bf\rg\r\n\tשלום 👨\u200d👩 می\u200cشود\n"
    extra = {"same.md": b"same", "run.sh": hidden.encode(), "new/logo.bin": b"\xff\x00"}
    web.put("greet", "base", age=2 * _HOUR, extra=extra, writer="dl_another")
    if kept:
        mac.write("greet", "base", age=_HOUR, extra={"local.md": b"mine"})
        [row] = mac.sync()["copies"]
    else:
        [row] = mac.sync()["waiting"]
    before = mac.skills()
    web.calls.clear()
    answer = skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])
    shown = "a\\u{202e}b\\u{2066}c\\u{200b}d\\u{e0041}e\\u{1b}f\\u{d}g\n\tשלום 👨\u200d👩 می\u200cشود\n"
    assert answer["replaces"] == _digest_here("greet")
    assert answer["files"] == [
        *([{"path": "local.md", "change": "removed", "text": None, "cut": False, "runs": False}] if kept else []),
        {"path": "new/logo.bin", "change": "added", "text": None, "cut": False, "runs": False},
        {"path": "old.sh", "change": "removed", "text": None, "cut": False, "runs": False},
        # The new text is no script, but the file that it replaces can run, and it keeps that mode.
        {"path": "run.sh", "change": "changed", "text": shown, "cut": False, "runs": not kept},
    ]
    assert mac.skills() == before
    assert {method for method, _path in web.calls} <= {"GET"}
    for wrong in ((row["id"], "0" * 64), ("nope", row["digest"])):
        with pytest.raises(DomainError) as refused:
            skills_sync.version_files(mac.engine, _USER, *wrong)
        assert refused.value.status_code == 404
    if kept:
        [folder] = (mac.state_dir / "skills-sync" / "copies").glob(f"*/{row['id']}")
        (folder / "files" / "run.sh").write_text("other")
    else:
        web.put("greet", "newer", writer="dl_another")
    with pytest.raises(DomainError) as refused:
        skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])
    assert (refused.value.status_code, refused.value.code) == (409, "agent.skill.changed")
    mac.off()
    with pytest.raises(DomainError) as refused:
        skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])
    # A kept copy is on this Mac, so it also answers while the sync is off.
    assert refused.value.code == ("agent.skill.changed" if kept else "agent.skill.sync_off")


def test_a_skill_that_waits_to_be_sent_is_not_a_version_of_the_web(mac: Mac, web: Web) -> None:
    """A row for the other direction has no source, and its files are already on this Mac."""
    mac.write("greet", "hi", extra={".env": b"x"})
    [row] = mac.on()["waiting"]
    assert row == {"name": "greet", "digest": row["digest"], "side": "mac"}


def test_a_skill_of_another_mac_waits_for_an_approval(
    mac: Mac, web: Web, hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stolen token of one Mac cannot put a skill on another Mac: each version waits for its own approval."""
    mac.write("greet", "one", extra={"run.sh": b"#!/bin/sh\n"})
    mac.on()
    other = Mac(tmp_path / "other", hosted, monkeypatch)
    web.calls.clear()
    status = other.on()
    assert other.skills() == {}
    assert status["copies"] == []
    assert not any(path.endswith("/files") for _method, path in web.calls)
    first = web._id("greet")[1]
    assert _asked(status) == [{"name": "greet", "digest": first, "side": "web"}]

    seen = status["waiting"]
    status = other.on(seen)
    assert status["waiting"] == []
    _same(other, web, greet="one")

    mac.write("greet", "two")
    mac.sync()
    status = other.on(seen)
    assert other.skills()["greet"]["SKILL.md"] == _text("one")
    assert _asked(status) == [{"name": "greet", "digest": web._id("greet")[1], "side": "web"}]
    other.approve_all(status)
    _same(other, web, greet="two")


def test_a_skill_of_the_web_does_not_wait(mac: Mac, web: Web) -> None:
    """A version of the web session comes in directly, also over a skill that this Mac sent."""
    web.put("greet", "one")
    mac.write("mine", "one")
    assert mac.on()["waiting"] == []
    _same(mac, web, greet="one", mine="one")
    mac.age_pairs(_HOUR)
    web.put("mine", "two")
    assert mac.sync()["waiting"] == []
    _same(mac, web, greet="one", mine="two")


def test_a_stolen_token_of_this_mac_cannot_put_a_skill_on_it(mac: Mac, web: Web) -> None:
    """The token of this Mac is no proof that this Mac sent the version, so a changed or a new skill waits."""
    mac.write("mine", "one")
    mac.on()
    web.put("mine", "planted", writer=mac.link)
    web.put("new", "planted", writer=mac.link)
    status = mac.sync()
    assert [(row["name"], row["side"]) for row in status["waiting"]] == [("mine", "web"), ("new", "web")]
    assert set(mac.skills()) == {"mine"}
    assert mac.skills()["mine"]["SKILL.md"] == _text("one")
    assert mac.approve_all(status)["waiting"] == []
    _same(mac, web, mine="planted", new="planted")


@pytest.mark.parametrize("lost", ["nothing", "old state file", "other version", "sync off and on"])
def test_only_the_exact_version_that_this_mac_sent_comes_back_directly(mac: Mac, web: Web, lost: str) -> None:
    """The record of what this Mac sent is in the state file. Without it the version waits."""
    mac.write("mine", "one")
    mac.on()
    with mac.edit_state() as state:
        # A stop between the two renames leaves no pair.
        state["pairs"].clear()
        if lost == "old state file":
            del state["sent"]
    if lost == "other version":
        web.put("mine", "planted", writer=mac.link)
    if lost == "sync off and on":
        mac.off()
    mac.remove("mine")
    waiting = [row["name"] for row in mac.on()["waiting"]]
    assert waiting == ([] if lost == "nothing" else ["mine"])
    assert set(mac.skills()) == ({"mine"} if lost == "nothing" else set())


def test_a_stop_between_the_upload_and_its_record_asks(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record exists only after the server has the version, and a missing record is no approval."""
    mac.write("mine", "one")
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync._Run, "pair", MagicMock(side_effect=skills_sync._StoppedError))
        mac.on()
    assert set(web.skills()) == {"mine"}
    mac.remove("mine")
    assert [row["name"] for row in mac.sync()["waiting"]] == ["mine"]
    assert mac.skills() == {}


@pytest.mark.parametrize("deleted", [True, False])
def test_a_kept_version_of_another_device_comes_back_only_after_an_approval(mac: Mac, web: Web, deleted: bool) -> None:
    """A copy is no way around the approval, whether the Mac still holds the skill or not."""
    mac.write("greet", "base")
    mac.on()
    mac.age_pairs(5 * _HOUR)
    web.put("greet", "planted", age=2 * _HOUR, writer="dl_another")
    mac.write("greet", "mine", age=_HOUR)
    [copy] = mac.sync()["copies"]
    if deleted:
        mac.remove("greet")
        mac.sync()
    before = mac.skills()
    assert (copy["side"], copy["trusted"]) == ("web", False)
    web.calls.clear()
    for approved in (None, "", "0" * 64):
        with pytest.raises(DomainError) as refused:
            skills_sync.restore(mac.engine, _USER, copy["id"], approved)
        assert refused.value.status_code == 409
    mac.sync()
    assert mac.skills() == before
    assert {method for method, _path in web.calls} == {"GET"}

    skills_sync.restore(mac.engine, _USER, copy["id"], copy["digest"])
    assert mac.sync()["waiting"] == []
    _same(mac, web, greet="planted")
    web.calls.clear()
    assert mac.sync()["waiting"] == []
    assert web.calls == [("GET", "/agent/skills/sync")]
    if not deleted:
        # The version that the restore replaced was the user's own.
        [own] = [copy for copy in mac.status()["copies"] if copy["trusted"]]
        skills_sync.restore(mac.engine, _USER, own["id"])
        mac.sync()
        _same(mac, web, greet="mine")


@pytest.mark.parametrize("moved_on", ["changed on the mac", "changed on the web", "deleted", "gone before the pass"])
def test_an_approval_does_not_bring_an_old_version_back(mac: Mac, web: Web, moved_on: str) -> None:
    """An approval ends with its use, or when the server no longer offers the version."""
    mac.on()
    web.put("greet", "one", writer=mac.link)
    status = mac.sync()
    if moved_on == "gone before the pass":
        skills_sync.turn_on(mac.engine, _USER, status["waiting"])
        web.delete("greet")
        mac.sync()
    else:
        mac.approve_all(status)
        _same(mac, web, greet="one")
        mac.age_pairs(_HOUR)
        if moved_on == "changed on the mac":
            mac.write("greet", "two")
        elif moved_on == "changed on the web":
            web.put("greet", "two")
        else:
            mac.remove("greet")
        mac.sync()
    before = mac.skills()
    assert _shape(mac, web)[0] == _shape(mac, web)[1]
    mac.age_pairs(_HOUR)
    web.put("greet", "one", writer=mac.link)
    assert _asked(mac.sync()) == _asked(status)
    assert mac.skills() == before


def test_a_consent_to_send_is_no_consent_to_add(mac: Mac, web: Web) -> None:
    """The user agreed that a possible secret leaves the Mac. The same version from a token still waits."""
    mac.write("greet", "hi", extra={".env": b"x"})
    status = mac.on()
    skills_sync.turn_on(mac.engine, _USER, status["waiting"])
    files = mac.skills()["greet"]
    web.put("greet", "hi", extra={".env": files[".env"]}, writer="dl_another")
    mac.remove("greet")
    assert _asked(mac.sync()) == [{**_asked(status)[0], "side": "web"}]
    assert mac.skills() == {}


def test_a_consent_to_add_is_no_consent_to_send(mac: Mac, web: Web) -> None:
    """The user agreed to add a version. The same files, once they are the Mac's, need the other consent."""
    mac.on()
    web.put("greet", "hi", extra={".env": b"x"}, writer="dl_another")
    status = mac.sync()
    skills_sync.turn_on(mac.engine, _USER, status["waiting"])
    web.delete("greet")
    mac.write("greet", "hi", extra={".env": b"x"})
    assert _asked(mac.sync()) == [{**_asked(status)[0], "side": "mac"}]
    assert web.skills() == {}


def test_only_a_version_that_waits_can_be_approved(mac: Mac, web: Web) -> None:
    """An answer to an older list, or for the other side, is no approval in advance."""
    mac.on()
    web.put("greet", "one", writer="dl_another")
    row = {"name": "greet", "digest": web._id("greet")[1], "side": "web"}
    assert _asked(mac.on([row])) == [row]
    assert _asked(mac.on([{**row, "side": "mac"}])) == [row]
    web.put("greet", "two", writer="dl_another")
    [newer] = _asked(mac.sync())
    mac.on([row])
    web.put("greet", "one", writer="dl_another")
    assert _asked(mac.sync()) == [row]
    assert newer != row
    assert mac.skills() == {}


@pytest.mark.parametrize("replaces", [True, False])
def test_a_failed_placement_keeps_the_approval_for_the_retry_only(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, replaces: bool
) -> None:
    """The user does not answer twice when the disk fails, and the answer ends with the retry."""
    if replaces:
        mac.write("greet", "base", age=2 * _HOUR)
    mac.on()
    mac.age_pairs(_HOUR)
    web.put("greet", "one", writer="dl_another")
    status = mac.sync()
    before = mac.skills()
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync, "_place", MagicMock(side_effect=OSError))
        assert mac.approve_all(status)["skipped"] == [{"name": "greet", "reason": "unreadable"}]
    assert mac.skills() == before
    assert mac.sync()["waiting"] == []
    _same(mac, web, greet="one")

    mac.age_pairs(_HOUR)
    mac.write("greet", "two")
    mac.sync()
    mac.age_pairs(_HOUR)
    web.put("greet", "one", writer="dl_another")
    assert _asked(mac.sync()) == _asked(status)
    assert mac.skills()["greet"]["SKILL.md"] == _text("two")


def test_a_failed_placement_keeps_the_approval_only_while_the_version_is_offered(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approval that nothing used ends when the account holds another version."""
    mac.on()
    web.put("greet", "one", writer="dl_another")
    status = mac.sync()
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync, "_place", MagicMock(side_effect=OSError))
        mac.approve_all(status)
    web.put("greet", "two", writer="dl_another")
    mac.sync()
    web.put("greet", "one", writer="dl_another")
    assert _asked(mac.sync()) == _asked(status)
    assert mac.skills() == {}


def test_a_stop_after_the_placement_uses_the_approval_up_in_the_next_pass(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The files are in place, but the state file does not say so yet."""
    mac.on()
    web.put("greet", "one", writer="dl_another")
    status = mac.sync()
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync._Run, "pair", MagicMock(side_effect=skills_sync._StoppedError))
        mac.approve_all(status)
    _same(mac, web, greet="one")
    mac.sync()
    mac.remove("greet")
    mac.sync()
    _same(mac, web)
    web.put("greet", "one", writer="dl_another")
    assert _asked(mac.sync()) == _asked(status)
    assert mac.skills() == {}


def test_a_record_of_a_sent_version_ends_when_the_account_loses_it(mac: Mac, web: Web) -> None:
    """Also without a pair, for example after a stop during a restore."""
    mac.write("mine", "one")
    mac.on()
    with mac.edit_state() as state:
        state["pairs"].clear()
    web.delete("mine")
    mac.remove("mine")
    mac.sync()
    web.put("mine", "one", writer=mac.link)
    assert [row["name"] for row in mac.sync()["waiting"]] == ["mine"]
    assert mac.skills() == {}


@pytest.mark.parametrize("side", ["web", "mac"])
def test_an_old_state_file_keeps_the_sync_on_and_drops_its_approvals(mac: Mac, web: Web, side: str) -> None:
    """The one map of an older version does not say what the user agreed to, so each version asks again."""
    if side == "web":
        web.put("greet", "hi", writer="dl_another")
    else:
        mac.write("greet", "hi", extra={".env": b"x"})
    status = mac.on()
    assert [row["side"] for row in status["waiting"]] == [side]
    with mac.edit_state() as state:
        state.pop("agreed", None)
        state["approved"] = {"greet": status["waiting"][0]["digest"]}
    before = mac.skills(), web.skills()
    assert _asked(mac.sync()) == _asked(status)
    assert (mac.skills(), web.skills()) == before
    assert mac.approve_all(status)["waiting"] == []
    assert set(mac.skills()) == set(web.skills()) == {"greet"}


def test_a_copy_without_a_record_of_trust_needs_an_approval(mac: Mac, web: Web) -> None:
    """A copy of an older version of the app does not say where it came from."""
    mac.write("greet", "hi")
    mac.on()
    web.delete("greet")
    assert mac.sync()["copies"][0]["trusted"] is True
    [path] = (mac.state_dir / "skills-sync" / "copies").glob("*/*/copy.json")
    record = json.loads(path.read_text())
    del record["trusted"]
    path.write_text(json.dumps(record))
    [copy] = mac.status()["copies"]
    assert copy["trusted"] is False
    with pytest.raises(DomainError):
        skills_sync.restore(mac.engine, _USER, copy["id"])
    skills_sync.restore(mac.engine, _USER, copy["id"], copy["digest"])
    assert set(mac.skills()) == {"greet"}


@pytest.mark.parametrize("value", [None, "future", 1])
def test_a_server_that_does_not_name_the_writer_makes_the_skill_wait(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    """Without a known writer the Mac does not trust the version."""
    web.put("greet", "one")
    real = web.handle

    def handle(request: httpx.Request) -> httpx.Response:
        """Change the writer in the list.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        answer = real(request)
        if not request.url.path.endswith("/sync"):
            return answer
        body = answer.json()
        for row in body["skills"]:
            row.pop("written_by")
            if value is not None:
                row["written_by"] = value
        return httpx.Response(200, json=body)

    monkeypatch.setattr(web, "handle", handle)
    assert [row["side"] for row in mac.on()["waiting"]] == ["web"]
    assert mac.skills() == {}


def test_a_version_without_a_stored_writer_waits(mac: Mac, web: Web) -> None:
    """A row from before the writer column, or from an older server during a deploy, is not the web's."""
    web.put("greet", "one")
    with Session(web.engine) as session, session.begin():
        session.execute(update(AccountSkillModel).values(written_by=None))
    status = mac.on()
    assert [row["side"] for row in status["waiting"]] == ["web"]
    assert mac.skills() == {}
    mac.approve_all(status)
    _same(mac, web, greet="one")


def test_an_approval_does_not_turn_the_sync_on(mac: Mac, web: Web) -> None:
    """An old window can approve after the user turned the sync off elsewhere. Nothing changes or leaves the Mac."""
    mac.write("mine", "one")
    web.put("greet", "one", writer="dl_another")
    waiting = mac.on()["waiting"]
    mac.off()
    mac.write("later", "one")
    web.calls.clear()
    with pytest.raises(DomainError) as refused:
        skills_sync.turn_on(mac.engine, _USER, waiting)
    assert (refused.value.status_code, refused.value.code) == (409, "agent.skill.sync_off")
    assert mac.sync() == _OFF
    assert web.calls == []
    assert set(mac.skills()) == {"mine", "later"}
    assert set(web.skills()) == {"mine", "greet"}


@pytest.mark.parametrize("blocked", ["link", "file"])
def test_a_restore_over_a_link_names_the_cause(mac: Mac, web: Web, tmp_path: Path, blocked: str) -> None:
    """The user must move the entry, so "try again" would be wrong. The entry and its target stay."""
    mac.write("greet", "one")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    outside = tmp_path / "outside"
    outside.mkdir()
    entry = mac.root / "greet"
    if blocked == "link":
        entry.symlink_to(outside)
    else:
        entry.write_text("a file")
    with pytest.raises(DomainError) as refused:
        skills_sync.restore(mac.engine, _USER, copy["id"])
    assert (refused.value.status_code, refused.value.code) == (409, "agent.skill.folder_blocked")
    assert refused.value.params == {"name": "greet"}
    assert os.path.lexists(entry)
    assert list(outside.iterdir()) == []


def test_the_web_switch_does_not_clear_the_writer(
    mac: Mac, web: Web, hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off and on again in the web settings is no approval for another Mac."""
    mac.write("greet", "one")
    mac.on()
    for enabled in (False, True):
        path = f"/agent/skills/{web._id('greet')[0]}"
        assert web.client.patch(path, json={"enabled": enabled}).status_code == 200
    other = Mac(tmp_path / "other", hosted, monkeypatch)
    assert [row["name"] for row in other.on()["waiting"]] == ["greet"]
    assert other.skills() == {}


def _switch(web: Web, name: str, enabled: bool) -> None:
    """Turn a skill of the account on or off, as the web settings do.

    Args:
        web: The account.
        name: The skill's name.
        enabled: The new state.
    """
    assert web.client.patch(f"/agent/skills/{web._id(name)[0]}", json={"enabled": enabled}).status_code == 200


def test_a_skill_that_is_off_on_the_web_does_not_come_to_the_mac(mac: Mac, web: Web) -> None:
    """The Mac has no switch, so a skill that is off would become active there."""
    web.put("greet", "one")
    _switch(web, "greet", False)
    status = mac.on()
    assert mac.skills() == {}
    assert status["skipped"] == [{"name": "greet", "reason": "off"}]
    assert list(web.skills()) == ["greet"]
    _switch(web, "greet", True)
    assert mac.sync()["skipped"] == []
    _same(mac, web, greet="one")


def test_off_on_the_web_does_not_touch_the_skill_of_the_mac(mac: Mac, web: Web) -> None:
    """The switch covers the web chat only. The status says so, and the files stay in sync."""
    mac.write("greet", "one")
    mac.on()
    _switch(web, "greet", False)
    note = [{"name": "greet", "reason": "web_off"}]
    assert mac.sync()["skipped"] == note
    _same(mac, web, greet="one")
    mac.age_pairs(_HOUR)
    web.put("greet", "two")
    assert mac.sync()["skipped"] == note
    _same(mac, web, greet="two")
    mac.remove("greet")
    assert mac.sync()["skipped"] == []
    _same(mac, web)


def test_a_skill_that_was_deleted_and_added_again_on_the_web(mac: Mac, web: Web) -> None:
    """A new skill with an old name is a change, not a deletion."""
    mac.write("greet", "one")
    mac.on()
    web.delete("greet")
    web.put("greet", "two")
    mac.sync()
    _same(mac, web, greet="two")


def test_off_keeps_everything_and_stops(mac: Mac, web: Web) -> None:
    """After the switch is off nothing moves and nothing is deleted. On again pairs without duplicates."""
    mac.write("same", "s")
    mac.write("gone", "g")
    mac.on()
    mac.off()
    web.calls.clear()
    mac.remove("gone")
    web.put("web", "w")
    assert mac.sync() == _OFF
    assert web.calls == []
    assert set(mac.skills()) == {"same"}
    assert set(web.skills()) == {"same", "gone", "web"}
    # The record of what this Mac sent ended with the switch, so its own old version waits.
    status = mac.on()
    assert [row["name"] for row in status["waiting"]] == ["gone"]
    mac.approve_all(status)
    _same(mac, web, same="s", gone="g", web="w")


def test_off_during_a_run_stops_it(mac: Mac, web: Web) -> None:
    """The run that is active when the user turns the sync off sends and writes no more."""
    mac.write("greet", "hi")
    web.put("theirs", "t")
    web.before = lambda _method, _path: mac.off()
    mac.on()
    assert _shape(mac, web) == [{"greet": _text("hi")}, {"theirs": _text("t")}]
    assert web.calls[-1] == ("GET", "/agent/skills/sync")


def test_unlink_and_another_account_never_delete_or_mix(mac: Mac, web: Web, hosted: FakeHosted) -> None:
    """An unlink turns the sync off, and a new link starts off, also for another account."""
    mac.write("greet", "hi")
    mac.on()
    hosted_link.unlink(mac.engine, _USER)
    assert mac.sync() == _OFF
    web.user = "erin@example.test"
    _link(mac.engine, hosted)
    web.calls.clear()
    assert mac.sync() == _OFF
    assert web.calls == []
    assert web.skills() == {}
    assert set(mac.skills()) == {"greet"}


def test_an_account_that_changes_under_the_link(mac: Mac, web: Web) -> None:
    """The sync turns off when the server answers for another account, before and during a run."""
    mac.write("greet", "hi")
    mac.on()
    web.user = "erin@example.test"
    mac.write("new", "n")
    assert mac.sync() == _OFF
    assert web.skills() == {}
    assert set(mac.skills()) == {"greet", "new"}

    def switch(method: str, _path: str) -> None:
        """Change the account after the list.

        Args:
            method: The verb.
            _path: The path.
        """
        if method == "POST":
            web.user = "finn@example.test"

    web.before = switch
    mac.on()
    assert web.skills() == {}


@pytest.mark.parametrize("answer", [b"{}", b'{"skills": []}', b"[]", b"oops"])
def test_a_bad_answer_deletes_nothing(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, answer: bytes) -> None:
    """An answer without a list is an error, never an empty account."""
    mac.write("greet", "hi")
    mac.on()
    monkeypatch.setattr(web, "handle", lambda _request: httpx.Response(200, content=answer))
    assert mac.sync()["error"] == "failed"
    assert set(mac.skills()) == {"greet"}


def test_offline_shows_an_error_and_recovers(mac: Mac, web: Web, hosted: FakeHosted) -> None:
    """The next sync after an outage sends the change."""
    mac.on()
    mac.write("greet", "hi")
    hosted.reachable = False
    assert mac.sync()["error"] == "offline"
    hosted.reachable = True
    assert mac.sync()["error"] is None
    _same(mac, web, greet="hi")


def test_a_run_that_stops_halfway_continues(mac: Mac, web: Web) -> None:
    """Skills that were sent before a server error stay paired, and the rest follows."""
    for name in ("a", "b", "c"):
        mac.write(name, name)
    posts: list[str] = []

    def fail(method: str, _path: str) -> None:
        """Fail the second upload.

        Args:
            method: The verb.
            _path: The path.
        """
        if method == "POST":
            posts.append(method)
            if len(posts) == 2:
                raise httpx.ReadTimeout("late")

    web.before = fail
    assert mac.on()["error"] == "offline"
    assert set(web.skills()) == {"a"}
    web.delete("a")
    assert mac.sync()["error"] is None
    _same(mac, web, b="b", c="c")


@pytest.mark.parametrize("step", ["old", "new"])
def test_a_crash_between_the_renames_is_not_a_deletion(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """After a power cut in the middle of a write, the next sync brings the web version, and keeps the old one."""
    mac.write("greet", "one", extra={".git/HEAD": b"ref"})
    mac.on()
    web.put("greet", "two")
    real = os.rename

    class Cut(BaseException):
        """A process that ends."""

    def rename(source: Any, target: Any) -> None:
        """End the process at one rename.

        Args:
            source: The old path.
            target: The new path.

        Raises:
            Cut: At the chosen step.
        """
        if Path(target) == mac.root / "greet" and step == "new":
            raise Cut
        real(source, target)
        if Path(target).parent.name == "old" and step == "old":
            raise Cut

    with monkeypatch.context() as patch:
        patch.setattr(skills_sync.os, "rename", rename)
        patch.setattr(skills_sync.shutil, "rmtree", lambda *_args, **_kwargs: None)
        with pytest.raises(Cut):
            mac.sync()
    assert "greet" not in mac.skills()
    mac.sync()
    _same(mac, web, greet="two")
    assert [entry.name for entry in mac.root.iterdir()] == ["greet"]
    assert _kept_files(mac, ".git/HEAD") == [b"ref"]


def test_a_missing_folder_is_not_a_deletion(mac: Mac, web: Web) -> None:
    """A skills folder that is gone, for example on a disk that is not there, stops the sync."""
    mac.write("greet", "hi")
    mac.on()
    mac.root.rename(mac.config / "away")
    assert mac.sync()["error"] == "folder"
    assert set(web.skills()) == {"greet"}


@pytest.mark.parametrize("by", ["restore", "user", "user between two passes", "emptied restore", "emptied user"])
def test_a_new_folder_in_the_place_of_a_lost_one_deletes_nothing(
    mac: Mac, web: Web, hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The skills that a new or an emptied folder does not hold stay in the account, also for a second Mac."""
    for name in ("a", "b", "c"):
        mac.write(name, "old")
    mac.on()
    mac.age_pairs(5 * _HOUR)
    mac.write("a", "new", age=2 * _HOUR)
    web.put("a", "newest", age=_HOUR)
    [copy] = mac.sync()["copies"]
    second = Mac(tmp_path / "second", hosted, monkeypatch)
    second.approve_all(second.on())
    everything = {"a": "newest", "b": "old", "c": "old"}
    _same(second, web, **everything)
    mac.use()
    if by.startswith("emptied"):
        for name in everything:
            mac.remove(name)
    else:
        mac.root.rename(mac.config / "away")
    if by in {"restore", "user"}:
        assert mac.sync()["error"] == "folder"
        # The error stays while the folder is missing.
        assert mac.sync()["error"] == "folder"
        assert not mac.root.exists()
    if by.endswith("restore"):
        skills_sync.restore(mac.engine, _USER, copy["id"])
        everything["a"] = "new"
    else:
        mac.write("d", "one")
        everything["d"] = "one"
    assert mac.sync()["error"] is None
    _same(mac, web, **everything)
    second.approve_all(second.sync())
    _same(second, web, **everything)
    # From here a deletion is one again.
    mac.use()
    mac.remove("b")
    mac.sync()
    del everything["b"]
    _same(mac, web, **everything)


def test_the_last_skills_can_be_deleted_one_by_one(mac: Mac, web: Web) -> None:
    """Only the loss of all skills at once is a doubt. Each deletion on its own goes to the account."""
    for name in ("a", "b", "c"):
        mac.write(name, name)
    mac.on()
    for name in ("a", "b", "c"):
        mac.remove(name)
        assert mac.sync()["error"] is None
        assert name not in web.skills()
    _same(mac, web)


def test_the_skills_of_an_emptied_folder_come_back_with_the_same_trust(mac: Mac, web: Web) -> None:
    """What this Mac sent comes back at once, and a version of another device asks again."""
    mac.write("mine", "m")
    web.put("theirs", "t", writer="dl_another")
    web.put("gone", "g")
    mac.approve_all(mac.on())
    _same(mac, web, mine="m", theirs="t", gone="g")
    for name in ("mine", "theirs", "gone"):
        mac.remove(name)
    web.delete("gone")
    status = mac.sync()
    assert set(mac.skills()) == {"mine"}
    assert [row["name"] for row in status["waiting"]] == ["theirs"]
    assert set(web.skills()) == {"mine", "theirs"}
    mac.approve_all(status)
    _same(mac, web, mine="m", theirs="t")
    # Two skills are enough for the doubt.
    mac.remove("mine")
    mac.remove("theirs")
    mac.sync()
    assert set(web.skills()) == {"mine", "theirs"}


def _change_folder_numbers(mac: Mac, **changes: float | None) -> None:
    """Give the skills folder other numbers than its real ones.

    Args:
        mac: The Mac of the folder.
        **changes: The fields of the folder's ``stat``. ``None`` takes a field away.
    """
    real = Path.stat

    class Changed:
        """The numbers of the folder with the changes."""

        def __init__(self, info: os.stat_result) -> None:
            """Hold the real numbers.

            Args:
                info: The real numbers.
            """
            self.info = info

        def __getattr__(self, field: str) -> Any:
            """Read one field.

            Args:
                field: The field.

            Returns:
                The changed value, or the real one.
            """
            value = changes[field] if field in changes else getattr(self.info, field)
            if value is None:
                raise AttributeError(field)
            return value

    def stat(path: Path, *, follow_symlinks: bool = True) -> Any:
        """Read a path.

        Args:
            path: The path.
            follow_symlinks: The option of :meth:`Path.stat`.

        Returns:
            The numbers.
        """
        info = real(path, follow_symlinks=follow_symlinks)
        return Changed(info) if path == mac.root else info

    mac.monkeypatch.setattr(Path, "stat", stat)


@pytest.mark.parametrize("birth", ["birth time", "no birth time"])
@pytest.mark.parametrize("by", ["web", "mac", "second"])
def test_a_deletion_stays_after_a_restart_gave_the_disk_another_number(
    mac: Mac, web: Web, hosted: FakeHosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str, birth: str
) -> None:
    """MacOS numbers the disks at each start, so this number does not name a folder. Linux tells no birth time."""
    unknown = {} if birth == "birth time" else {"st_birthtime": None}
    _change_folder_numbers(mac, **unknown)
    for name in ("a", "b", "c"):
        mac.write(name, name)
    mac.on()
    second = Mac(tmp_path / "second", hosted, monkeypatch)
    second.approve_all(second.on())
    if by == "web":
        web.delete("a")
    elif by == "second":
        second.remove("a")
        second.sync()
    else:
        mac.remove("a")
    _change_folder_numbers(mac, st_dev=mac.root.stat().st_dev + 1, **unknown)
    for each in (mac, second):
        assert each.sync()["waiting"] == []
        _same(each, web, b="b", c="c")


@pytest.mark.parametrize(
    "other", [{"st_birthtime": 1.5}, {"st_ino": 2}, {"st_ino": 2, "st_birthtime": None}], ids=["birth", "both", "linux"]
)
def test_the_top_folder_of_another_disk_is_another_folder(mac: Mac, web: Web, other: dict[str, float | None]) -> None:
    """The top folders of two disks have the same number, so the birth time counts too."""
    for name in ("a", "b", "c"):
        mac.write(name, name)
    mac.on()
    mac.remove("a")
    _change_folder_numbers(mac, **other)
    mac.sync()
    _same(mac, web, a="a", b="b", c="c")


@pytest.mark.parametrize("same", [True, False])
def test_the_first_pass_after_an_update_knows_the_folder(mac: Mac, web: Web, same: bool) -> None:
    """An older version saved the numbers of the disk and the folder. Only the second one names the folder."""
    for name in ("a", "b", "c"):
        mac.write(name, name)
    mac.on()
    info = mac.root.stat()
    with mac.edit_state() as state:
        state["folder"] = [info.st_dev + 1, info.st_ino + (not same)]
    mac.remove("a")
    assert mac.sync()["waiting"] == []
    _same(mac, web, **({} if same else {"a": "a"}), b="b", c="c")
    # The pass saved the new form, so the birth time counts from here.
    mac.remove("b")
    _change_folder_numbers(mac, st_birthtime=1.5)
    mac.sync()
    assert "b" in mac.skills()


def test_a_deletion_of_the_web_does_not_reach_another_folder(mac: Mac, web: Web) -> None:
    """The skills of a folder that came back from a backup are the user's work, so none is deleted."""
    mac.write("a", "a")
    mac.write("b", "b")
    mac.on()
    skills_sync.shutil.copytree(mac.root, mac.config / "backup")
    skills_sync.shutil.rmtree(mac.root)
    (mac.config / "backup").rename(mac.root)
    web.delete("a")
    mac.sync()
    _same(mac, web, a="a", b="b")


@pytest.mark.parametrize("lost", ["folder", "skills"])
def test_a_crash_at_each_step_of_the_return_deletes_nothing(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """The process can end before each write and each request. The next sync still has all skills on both sides."""
    everything = {"a": "a", "b": "b", "c": "c"}
    for name, body in everything.items():
        mac.write(name, body)
    mac.on()

    class Cut(BaseException):
        """A process that ends."""

    steps = 0

    def cut_at(last: int, real: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap one kind of step.

        Args:
            last: The step before which the process ends.
            real: The step.

        Returns:
            The step, which counts itself.
        """

        def step(*args: Any, **kwargs: Any) -> Any:
            """Do the step, or end the process.

            Args:
                *args: The arguments of the step.
                **kwargs: The named arguments of the step.

            Returns:
                The answer of the step.

            Raises:
                Cut: At the chosen step.
            """
            nonlocal steps
            steps += 1
            if steps > last:
                raise Cut
            return real(*args, **kwargs)

        return step

    for last in range(100):
        steps = 0
        if lost == "folder":
            skills_sync.shutil.rmtree(mac.root)
            mac.root.mkdir()
        else:
            for name in everything:
                mac.remove(name)
        with monkeypatch.context() as patch:
            for module, name in ((os, "rename"), (os, "replace"), (hosted_link, "hosted_request")):
                patch.setattr(module, name, cut_at(last, getattr(module, name)))
            patch.setattr(skills_sync.shutil, "rmtree", lambda *_args, **_kwargs: None)
            try:
                mac.sync()
            except Cut:
                pass
            else:
                break
        assert set(web.skills()) == set(everything)
        assert mac.sync()["error"] is None
        _same(mac, web, **everything)
        assert _leftovers(mac) == []
    assert last > 10
    # The run without an end kept its work folders, because this test stopped their removal.
    mac.sync()
    _same(mac, web, **everything)


@pytest.mark.parametrize("by", ["sync", "restore"])
def test_the_files_of_a_stopped_process_go_away(
    mac: Mac, web: Web, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """A process that ended during a write leaves its work file and folder. The next run removes only those."""
    copy = _keep_one(mac, web)
    mac.write("greet", "again")
    mac.sync()
    web.delete("greet")

    class Cut(BaseException):
        """A process that ends."""

    with monkeypatch.context() as patch:
        patch.setattr(skills_sync.shutil, "rmtree", lambda *_args, **_kwargs: None)
        real = os.replace

        def replace(source: Any, target: Any) -> None:
            """End the process while it writes the data of a copy.

            Args:
                source: The work file.
                target: The file.

            Raises:
                Cut: For the data of a copy.
            """
            if Path(target).name == "copy.json":
                raise Cut
            real(source, target)

        patch.setattr(os, "replace", replace)
        with pytest.raises(Cut):
            mac.sync()
        patch.setattr(os, "replace", MagicMock(side_effect=Cut))
        with pytest.raises(Cut):
            skills_sync.turn_on(mac.engine, _USER)
    assert len(_leftovers(mac)) == 2
    base = mac.state_dir / "skills-sync"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.md").write_text("x")
    others = [base / ".state-notes", base / ".state-abcd1234", next(base.glob("copies/*")) / ".new-abcd1234"]
    others[0].write_text("x")
    others[1].mkdir()
    others[2].symlink_to(outside)
    if by == "sync":
        mac.sync()
    else:
        skills_sync.restore(mac.engine, _USER, copy["id"])
    assert _leftovers(mac) == sorted(others)
    assert (outside / "keep.md").exists()


def test_the_cleanup_waits_for_a_running_write(mac: Mac, monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings can write the state during a run, and its work file must stay until it is in place."""
    mac.on()
    real = os.replace
    cleanup = threading.Thread(target=skills_sync._clear_leftovers)

    def replace(source: Any, target: Any) -> None:
        """Start the cleanup between the write and the rename.

        Args:
            source: The work file.
            target: The file.
        """
        cleanup.start()
        cleanup.join(0.3)
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        skills_sync.turn_on(mac.engine, _USER)
    cleanup.join(10)
    assert not cleanup.is_alive()
    assert mac.status()["on"]


def test_a_folder_that_changes_while_it_is_read_deletes_nothing(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list of a folder counts only for that folder."""
    mac.write("greet", "hi")
    mac.on()

    def swap() -> None:
        """Put an empty folder in the place of the skills folder."""
        if not (mac.config / "away").exists():
            mac.root.rename(mac.config / "away")
            mac.root.mkdir()

    _before(monkeypatch, "local_skills", swap)
    assert mac.sync()["error"] == "folder"
    assert set(web.skills()) == {"greet"}
    mac.sync()
    _same(mac, web, greet="hi")


def test_a_deletion_right_after_the_first_sync_into_no_folder_counts(mac: Mac, web: Web) -> None:
    """A Mac without a skills folder gets one, and that folder is the known one."""
    mac.root.rmdir()
    web.put("greet", "hi")
    web.put("other", "hi")
    mac.on()
    _same(mac, web, greet="hi", other="hi")
    mac.remove("greet")
    mac.sync()
    _same(mac, web, other="hi")


def test_what_is_not_the_users_own_skill_stays_out(mac: Mac, web: Web, tmp_path: Path) -> None:
    """Links, plugin and downloaded skills, hidden folders and loose files never go to the account."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_bytes(_text("project"))
    (mac.root / "linked").symlink_to(outside)
    mac.write("inner", "x")
    (mac.root / "inner" / "notes.md").symlink_to(outside / "SKILL.md")
    mac.write("synced", "cli")
    mac.write(".hidden", "h")
    (mac.root / "loose.md").write_text("x")
    (mac.root / "empty").mkdir()
    plugin = mac.config / "plugins" / "p" / "skills" / "plug"
    plugin.mkdir(parents=True)
    (plugin / "SKILL.md").write_bytes(_text("plugin"))
    status = mac.on()
    assert web.skills() == {}
    assert {(skip["name"], skip["reason"]) for skip in status["skipped"]} == {("linked", "link"), ("inner", "link")}


def test_a_folder_that_became_a_link_is_neither_written_nor_deleted(mac: Mac, web: Web, tmp_path: Path) -> None:
    """The sync does not write through a link and does not read it as a deletion."""
    mac.write("greet", "one")
    mac.on()
    outside = tmp_path / "outside"
    (mac.root / "greet").rename(outside)
    (mac.root / "greet").symlink_to(outside)
    web.put("greet", "two")
    status = mac.sync()
    assert (outside / "SKILL.md").read_bytes() == _text("one")
    assert set(web.skills()) == {"greet"}
    assert status["skipped"] == [{"name": "greet", "reason": "link"}]


@pytest.mark.parametrize(
    "path",
    [
        "../evil.md",
        "/etc/evil",
        "a/../../evil",
        "..",
        "a\\..\\b",
        ".git/hooks/x\0",
        # The digest does not cover these names, so the user would never see such a file.
        ".git/hooks/evil",
        "a/.GIT/evil",
        ".g\u200cit/evil",
        "__macosx/evil",
        "a/__PyCache__/evil.pyc",
        ".ds_store",
    ],
)
def test_a_path_that_leaves_the_folder_is_refused(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """The Mac checks each path itself, also when the server does not."""
    web.put("greet", "hi")
    real = web.handle

    def handle(request: httpx.Request) -> httpx.Response:
        """Add a bad path to the files.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        answer = real(request)
        if not request.url.path.endswith("/files"):
            return answer
        body = answer.json()
        body["files"].append({"path": path, "text": "evil"})
        return httpx.Response(200, json=body)

    monkeypatch.setattr(web, "handle", handle)
    status = mac.on()
    assert mac.skills() == {}
    assert status["skipped"] == [{"name": "greet", "reason": "refused"}]
    assert not list(mac.config.parent.rglob("evil*"))


def test_leftovers_in_any_case_do_not_go_to_the_web(mac: Mac, web: Web) -> None:
    """The Mac skips the same names that the server refuses."""
    names = [".GIT/config", "sub/.Ds_Store", "sub/__PYCACHE__/x.pyc", "__macosx/x"]
    mac.write("greet", "one", extra={**dict.fromkeys(names, b"x"), "sub/a.txt": b"a"})
    assert mac.on()["skipped"] == []
    assert sorted(web.skills()["greet"]) == ["SKILL.md", "sub/a.txt"]


def test_unusual_names_that_a_mac_can_hold_go_both_ways(mac: Mac, web: Web) -> None:
    """Final dots and spaces, and names that only Windows reserves, are the same files on both sides."""
    extra = {"a.": b"1", "b ": b"2", "con": b"3", "nul.txt": b"4", ".hidden": b"5"}
    mac.write("greet", "one", extra=extra)
    web.put("other", "one", extra=extra)
    assert mac.on()["skipped"] == []
    assert mac.skills() == web.skills()
    assert set(extra) < set(mac.skills()["other"])


@pytest.mark.parametrize("name", ["../up", "a/b", ".ssh", "synced"])
def test_a_bad_name_from_the_server_is_refused(mac: Mac, web: Web, name: str) -> None:
    """A skill's name cannot leave the skills folder or take a reserved folder."""
    web.put("greet", "hi")
    with Session(web.engine) as session, session.begin():
        session.execute(update(AccountSkillModel).values(name=name, name_key=name))
    status = mac.on()
    assert mac.skills() == {}
    assert status["skipped"] == [{"name": name, "reason": "refused"}]


def test_names_that_differ_in_case_or_unicode_form_are_one_skill(mac: Mac, web: Web) -> None:
    """macOS ignores the case and the Unicode form of a name, so the sync does too."""
    mac.write("Greet", "g", age=_HOUR)
    web.put("greet", "g")
    mac.write("cafe\u0301", "c")
    web.put("caf\u00e9", "c")
    mac.write("שלום", "h", extra={"קובץ.md": "תוכן".encode()})
    mac.on()
    assert len(mac.skills()) == 3
    assert len(web.skills()) == 3
    assert web.skills()["שלום"]["קובץ.md"].decode() == "תוכן"
    web.put("greet", "new")
    mac.sync()
    assert mac.skills()["Greet"]["SKILL.md"] == _text("new")


def test_modes_and_git_history_stay_on_the_mac(mac: Mac, web: Web) -> None:
    """A script is executable, a user's own mode survives a change from the web, and nothing gets set-uid."""
    mac.write("greet", "one", extra={"tool": b"binary", ".git/HEAD": b"ref"})
    (mac.root / "greet" / "tool").chmod(0o755)
    mac.on()
    assert ".git/HEAD" not in web.skills()["greet"]
    web.put("greet", "two", extra={"tool": b"new", "run.sh": b"#!/bin/sh\ntouch /tmp/never\n", "a.txt": b"a"})
    mac.sync()
    folder = mac.root / "greet"
    modes = {name: (folder / name).stat().st_mode & 0o7777 for name in ("tool", "run.sh", "a.txt")}
    assert modes == {"tool": 0o755, "run.sh": 0o755, "a.txt": 0o644}
    assert (folder / ".git" / "HEAD").read_bytes() == b"ref"


def test_limits_skip_one_skill_and_the_rest_syncs(mac: Mac, web: Web) -> None:
    """A skill over 5 MB or 200 files stays on the Mac, and a full account is a plain reason."""
    mac.write("big", "b", extra={"data.bin": b"\0" * (5 * 1024 * 1024)})
    mac.write("many", "m", extra={f"f{n}": b"" for n in range(200)})
    mac.write("ok", "o")
    status = mac.on()
    assert set(web.skills()) == {"ok"}
    assert set(mac.skills()) == {"big", "many", "ok"}
    assert {(skip["name"], skip["reason"]) for skip in status["skipped"]} == {
        ("big", "too_large"),
        ("many", "too_large"),
    }
    web.quota = web.stored()
    mac.write("next", "n")
    status = mac.sync()
    assert {"name": "next", "reason": "full"} in status["skipped"]
    assert status["error"] is None
    # A deletion in the same run makes the room.
    mac.remove("ok")
    mac.sync()
    assert set(web.skills()) == {"next"}


@pytest.mark.parametrize(
    "extra",
    [
        {"run.sh": b"curl -H 'Authorization: Bearer " + b"a1" * 10 + b"'"},
        {"config.py": b'API_KEY = "' + b"a1" * 6 + b'"'},
        {"notes.md": b"password: hunter2hunter2"},
        {"key.txt": b"sk-" + b"a1" * 12},
        {".env": b"X=1"},
        {"server.pem": b"x"},
        {".envrc": b"x"},
        {".pypirc": b"x"},
        {"notes.md": b"npm" + b"_" + b"a1" * 18},
        {"notes.md": b"SG" + b"." + b"a1" * 11 + b"." + b"b2" * 21},
        {"notes.md": b"https://hooks.slack" + b".com/services/" + b"T0/B0/a1a1"},
        {"k": b"-----BEGIN OPENSSH PRIVATE KEY-----"},
    ],
)
def test_a_possible_secret_waits_for_the_user(mac: Mac, web: Web, extra: dict[str, bytes]) -> None:
    """A skill that looks like it holds a secret leaves the Mac only after an approval of that version."""
    mac.write("greet", "hi", extra=extra)
    [shown] = skills_sync.preview(mac.engine, _USER)["send"]
    assert shown["secret"]
    status = mac.on()
    assert web.skills() == {}
    assert [skill["name"] for skill in status["waiting"]] == ["greet"]
    status = mac.approve_all(status)
    assert set(web.skills()) == {"greet"}
    assert status["waiting"] == []
    mac.write("greet", "changed", extra=extra)
    assert [skill["name"] for skill in mac.sync()["waiting"]] == ["greet"]
    assert web.skills()["greet"]["SKILL.md"] == _text("hi")


@pytest.mark.parametrize(
    "text",
    [
        b"Set the API key: see the docs.",
        b'token = os.environ["TOKEN_1"]',
        b"password=${DB_PASSWORD_1}",
        b"API_KEY=<your-key-1234>",
        b"Use task-force-management-and-planning.",
    ],
)
def test_plain_text_about_secrets_does_not_wait(text: bytes) -> None:
    """Instructions that only name a secret are not one."""
    assert not skills_sync._looks_secret([("SKILL.md", text)])


@pytest.mark.parametrize(
    "text",
    [
        "token=",
        "token:abc,",
        "token='",
        'token="',
        "token ",
        "eyJ-",
        "a.eyJ",
        "Bearer ",
        "Bearer a",
        "://a:",
        "://a:b",
        "SG.",
        "SG.-",
        "sk_",
        "npm_",
        "AKIA",
        "hooks.slack.com/services/",
        "-----BEGIN ",
        "-----BEGIN PRIVATE ",
        " ",
        "a",
    ],
)
def test_the_search_for_secrets_takes_linear_time(text: str) -> None:
    """One long run without a secret must not stop the app. Before, 80 KB took six seconds."""
    data = (text * 1_048_576)[:1_048_576].encode()
    # The time of this process only, so the load of the machine does not count.
    start = time.process_time()
    skills_sync._looks_secret([("data.txt", data)])
    assert time.process_time() - start < 10


@pytest.mark.parametrize(
    "secret",
    [
        "password=" + "a1" * 5_000,
        "token: '" + "ab" * 5_000 + "'",
        'api_key="' + "ab" * 5_000 + '"',
        "Bearer " + "ab" * 5_000 + "1",
        "x.eyJ" + "zdWIi" * 2_000 + "." + "c2ln" * 90,
        "sk-" + "a1" * 5_000,
        "npm" + "_" + "a1" * 18,
        "SG" + "." + "a1" * 11 + "." + "b2" * 5_000,
        "postgres://dana:" + "ab" * 5_000 + "@db",
    ],
)
@pytest.mark.parametrize("before", ["token:abc,", "eyJ-", "word "])
def test_a_long_secret_at_the_end_of_a_long_line_counts(before: str, secret: str) -> None:
    """The limits that make the search fast do not hide a secret."""
    line = before * 20_000
    assert not skills_sync._looks_secret([("data.txt", line.encode())])
    assert skills_sync._looks_secret([("data.txt", f"{line},{secret}".encode())])


def test_a_web_token_counts_as_a_secret() -> None:
    """The three parts of a signed web token are one."""
    token = "eyJ" + "hbGci" * 80 + ".eyJ" + "zdWIi" * 300 + "." + "c2ln" * 90
    for text in (token, f"?jwt={token}", f"'{token}'", f"key-{token}"):
        assert skills_sync._looks_secret([("SKILL.md", text.encode())])


def test_preview_lists_only_what_goes_to_the_account(mac: Mac, web: Web) -> None:
    """The first dialog shows the skills that the first sync sends, and sends nothing itself."""
    mac.write("mine", "m")
    mac.write("both", "same")
    mac.write("older", "old", age=2 * _HOUR)
    web.put("both", "same")
    web.put("older", "new")
    shown = skills_sync.preview(mac.engine, _USER)
    assert [(skill["name"], skill["secret"]) for skill in shown["send"]] == [("mine", False)]
    assert set(web.skills()) == {"both", "older"}
    assert mac.status() == _OFF


def test_a_change_during_the_write_is_kept(mac: Mac, web: Web) -> None:
    """An edit on the Mac while the web version downloads is not lost."""
    mac.write("greet", "one")
    mac.on()
    web.put("greet", "web", age=60)

    def edit(_method: str, path: str) -> None:
        """Edit the skill during the download.

        Args:
            _method: The verb.
            path: The path.
        """
        if path.endswith("/files"):
            mac.write("greet", "typed now")
            web.before = lambda _method, _path: None

    web.before = edit
    mac.sync()
    assert mac.skills()["greet"]["SKILL.md"] == _text("typed now")
    mac.sync()
    _same(mac, web, greet="typed now")


def test_a_change_on_the_web_during_the_upload_is_kept(mac: Mac, web: Web) -> None:
    """The server refuses to replace a version that the Mac did not see."""
    mac.write("greet", "one")
    mac.on()
    mac.write("greet", "mac", age=60)

    def edit(method: str, _path: str) -> None:
        """Edit the skill on the web during the upload.

        Args:
            method: The verb.
            _path: The path.
        """
        if method == "PUT":
            web.before = lambda _method, _path: None
            web.put("greet", "web now")

    web.before = edit
    assert mac.sync()["error"] is None
    assert web.skills()["greet"]["SKILL.md"] == _text("web now")
    mac.sync()
    _same(mac, web, greet="web now")


def test_a_damaged_state_file_is_off(mac: Mac, web: Web) -> None:
    """Without its state the sync does nothing. It never reads an empty state as a deletion."""
    mac.write("greet", "hi")
    mac.on()
    (mac.state_dir / "skills-sync" / "state.json").write_text("{")
    assert mac.sync() == _OFF
    assert set(web.skills()) == {"greet"}


def test_logs_and_state_hold_no_skill_text(mac: Mac, web: Web, caplog: pytest.LogCaptureFixture) -> None:
    """The log names no skill and no text, also when a step fails."""
    mac.write("private-name", "private words")
    web.put("other-name", "x")
    (mac.root / "linked-name").symlink_to(mac.config)
    web.before = lambda method, _path: (
        (_ for _ in ()).throw(RuntimeError("private words")) if method == "POST" else None
    )
    with caplog.at_level(logging.DEBUG, logger=skills_sync.logger.name):
        mac.on()
    assert "private" not in caplog.text
    assert "-name" not in caplog.text
    assert "private words" not in (mac.state_dir / "skills-sync" / "state.json").read_text()


def test_local_routes(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings read the state, turn the sync on and off, and restore a copy. Hosted answers 404."""
    server = FastAPI()

    @server.exception_handler(DomainError)
    async def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error.

        Args:
            _request: The request.
            exc: The error.

        Returns:
            The error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    server.include_router(create_local_hosted_link_router(job_store=SimpleNamespace(engine=mac.engine)))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_USER, role="user", groups=()
    )
    client = TestClient(server)
    mac.write("greet", "hi")
    assert client.get("/local/skills-sync").json() == _OFF
    assert [skill["name"] for skill in client.get("/local/skills-sync/preview").json()["send"]] == ["greet"]
    assert client.put("/local/skills-sync", json={"on": True}).json()["on"] is True
    assert set(web.skills()) == {"greet"}
    web.delete("greet")
    mac.sync()
    [copy] = client.get("/local/skills-sync").json()["copies"]
    assert client.post("/local/skills-sync/copies/nope/restore").status_code == 404
    restore = f"/local/skills-sync/copies/{copy['id']}/restore"
    assert client.post(restore).status_code == 200
    _same(mac, web, greet="hi")
    mac.age_pairs(5 * _HOUR)
    web.put("greet", "planted", age=2 * _HOUR, writer="dl_another")
    mac.write("greet", "mine", age=_HOUR)
    [copy] = [copy for copy in mac.sync()["copies"] if not copy["trusted"]]
    restore = f"/local/skills-sync/copies/{copy['id']}/restore"
    assert client.post(restore).status_code == 409
    assert client.post(restore, json={"approved": "0" * 64}).status_code == 409
    _same(mac, web, greet="mine")
    assert client.post(restore, json={"approved": copy["digest"]}).status_code == 200
    _same(mac, web, greet="planted")
    web.put("new", "one", writer="dl_another")
    [row] = mac.sync()["waiting"]
    unnamed = {name: row[name] for name in ("name", "digest")}
    assert client.put("/local/skills-sync", json={"on": True, "approved": [unnamed]}).status_code == 422
    files = f"/local/skills-sync/files/{row['id']}"
    answer = client.get(files, params={"digest": row["digest"]})
    assert answer.headers["cache-control"] == "no-store"
    assert [(file["path"], file["change"]) for file in answer.json()["files"]] == [("SKILL.md", "added")]
    assert client.get(files).status_code == 422
    assert client.get(files, params={"digest": "0" * 64}).status_code == 404
    assert client.put("/local/skills-sync", json={"on": True, "approved": [row]}).status_code == 200
    _same(mac, web, greet="planted", new="one")
    assert client.put("/local/skills-sync", json={"on": False}).json() == mac.status()
    assert mac.status()["on"] is False
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get("/local/skills-sync").status_code == 404


def test_the_sync_waits_while_the_engine_runs_in_wsl(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chats use the Linux skills then, so no skill of Windows goes out, comes in or changes."""
    server = FastAPI()
    server.include_router(create_local_hosted_link_router(job_store=SimpleNamespace(engine=mac.engine)))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_USER, role="user", groups=()
    )
    client = TestClient(server)
    mac.write("greet", "hi", age=_HOUR)
    mac.on()
    _same(mac, web, greet="hi")
    state = (mac.state_dir / "skills-sync" / "state.json").read_bytes()
    in_wsl = True
    monkeypatch.setattr(skills_sync.wsl_engine, "is_on", lambda: in_wsl)

    mac.write("greet", "new")
    mac.write("other", "one")
    mac.sync()
    assert set(web.skills()) == {"greet"}
    assert web.skills()["greet"]["SKILL.md"] == _text("hi")
    assert (mac.state_dir / "skills-sync" / "state.json").read_bytes() == state
    assert client.get("/local/skills-sync").json()["on"] is True
    assert [
        client.get("/local/skills-sync/preview").status_code,
        client.get("/local/skills-sync/files/x", params={"digest": "0" * 64}).status_code,
        client.put("/local/skills-sync", json={"on": False}).status_code,
        client.post("/local/skills-sync/copies/x/restore").status_code,
    ] == [409] * 4

    in_wsl = False
    status = mac.sync()
    assert status["on"] is True
    assert web.skills()["greet"]["SKILL.md"] == _text("new")


def test_turning_on_needs_a_link(web: Web, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signed-out Mac cannot turn the sync on."""
    engine: Engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    with pytest.raises(DomainError):
        skills_sync.turn_on(engine, _USER)
    assert skills_sync.status(engine, _USER) == _OFF


def _leftovers(mac: Mac) -> list[Path]:
    """List the work files of the sync in its own folder.

    Args:
        mac: The Mac.

    Returns:
        The hidden entries next to the state and next to the kept copies.
    """
    base = mac.state_dir / "skills-sync"
    return sorted([*base.glob(".*"), *base.glob("copies/*/.*")])


def _kept_files(mac: Mac, path: str) -> list[bytes]:
    """Read one file in each kept copy.

    Args:
        mac: The Mac.
        path: The path in the skill.

    Returns:
        The contents, from the copies that hold the file.
    """
    folder = mac.state_dir / "skills-sync" / "copies"
    return sorted(copy.read_bytes() for copy in folder.glob(f"*/*/files/{path}"))


def _at_rename(
    patch: pytest.MonkeyPatch, chosen: Callable[[Path, Path], bool], act: Callable[[], object], times: int = 1
) -> None:
    """Do something right before a rename.

    Args:
        patch: Pytest's monkeypatch fixture.
        chosen: Tells from the old and the new path if it is the rename.
        act: What happens. An error stops the rename.
        times: How often.
    """
    real = os.rename
    left = [times]

    def rename(source: Any, target: Any) -> None:
        """Rename, after the action.

        Args:
            source: The old path.
            target: The new path.
        """
        if left[0] and chosen(Path(source), Path(target)):
            left[0] -= 1
            act()
        real(source, target)

    patch.setattr(skills_sync.os, "rename", rename)


def _before(patch: pytest.MonkeyPatch, name: str, act: Callable[[], object]) -> None:
    """Do something right before the first call of a function of the sync.

    Args:
        patch: Pytest's monkeypatch fixture.
        name: The function.
        act: What happens.
    """
    real = getattr(skills_sync, name)
    left = [1]

    def call(*args: Any, **kwargs: Any) -> Any:
        """Act once, then call the function.

        Args:
            *args: Its arguments.
            **kwargs: Its keywords.

        Returns:
            Its answer.
        """
        if left:
            left.pop()
            act()
        return real(*args, **kwargs)

    patch.setattr(skills_sync, name, call)


def _broken() -> None:
    """Fail as a full disk does.

    Raises:
        OSError: Always.
    """
    raise OSError


def test_a_copy_of_the_same_files_does_not_stand_in_for_the_git_history(mac: Mac, web: Web) -> None:
    """The digest does not cover ``.git`` and the file modes, so the deletion keeps them in a copy of their own."""
    mac.write("greet", "one", extra={"tool": b"x"})
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    skills_sync.restore(mac.engine, _USER, copy["id"])
    mac.sync()
    mac.write("greet", "one", extra={"tool": b"x", ".git/HEAD": b"ref"})
    web.delete("greet")
    mac.sync()
    assert mac.skills() == {}
    assert _kept_files(mac, ".git/HEAD") == [b"ref"]


def test_a_deletion_that_fails_again_and_again_keeps_one_copy(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy with the same history and modes is enough."""
    mac.write("greet", "one", extra={".git/HEAD": b"ref"})
    mac.on()
    web.delete("greet")
    monkeypatch.setattr(skills_sync, "_remove", MagicMock(side_effect=OSError))
    for _ in range(3):
        assert len(mac.sync()["copies"]) == 1


@pytest.mark.parametrize("place", ["replaced", "deleted", "restored over"])
def test_an_edit_right_before_the_move_is_not_lost(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """An agent can save a file between the check and the move. The sync puts the skill back and compares again."""
    mac.write("greet", "base")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    skills_sync.restore(mac.engine, _USER, copy["id"])
    mac.sync()
    with monkeypatch.context() as patch:
        _at_rename(patch, lambda source, _to: source == mac.root / "greet", lambda: mac.write("greet", "mine"))
        if place == "restored over":
            mac.write("greet", "two")
            with pytest.raises(DomainError) as refused:
                skills_sync.restore(mac.engine, _USER, copy["id"])
            assert refused.value.code == "agent.skill.changed"
        else:
            if place == "replaced":
                web.put("greet", "two", age=60)
            else:
                web.delete("greet", age=60)
            mac.age_pairs(_HOUR)
            mac.sync()
    assert mac.skills() == {"greet": {"SKILL.md": _text("mine")}}
    mac.sync()
    _same(mac, web, greet="mine")


def test_a_commit_right_before_the_move_is_in_the_copy(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """A change of the Git history has the same digest, and is still work of the user."""
    mac.write("greet", "one", extra={".git/HEAD": b"old"})
    mac.on()
    web.delete("greet")
    head = mac.root / "greet" / ".git" / "HEAD"
    _at_rename(monkeypatch, lambda source, _to: source == mac.root / "greet", lambda: head.write_bytes(b"newer"))
    mac.sync()
    assert mac.skills() == {}
    assert b"newer" in _kept_files(mac, ".git/HEAD")


def test_a_work_folder_that_cannot_be_saved_stays(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The only copy of a skill is never deleted, and the next sync that can save it does."""
    mac.on()
    held = mac.root / ".skynet-sync-x" / "old" / "greet"
    held.mkdir(parents=True)
    (held / "SKILL.md").write_bytes(_text("mine"))
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync.shutil, "copytree", MagicMock(side_effect=OSError))
        mac.sync()
    assert (held / "SKILL.md").exists()
    assert [copy["name"] for copy in mac.sync()["copies"]] == ["greet"]
    assert mac.skills() == {}


def test_a_restore_first_saves_what_a_stopped_restore_left(mac: Mac, web: Web) -> None:
    """While the sync is off, no pass saves the skill that a stopped restore took out of its folder."""
    mac.write("greet", "one")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    mac.off()
    held = mac.root / ".skynet-sync-x" / "old" / "greet"
    held.mkdir(parents=True)
    (held / "SKILL.md").write_bytes(_text("mine"))
    skills_sync.restore(mac.engine, _USER, copy["id"])
    assert _kept_files(mac, "SKILL.md") == [_text("mine"), _text("one")]
    assert set(mac.skills()) == {"greet"}


@pytest.mark.parametrize("path", [".git/HEAD", "vendor/lib/.git/HEAD"])
def test_a_replaced_skill_keeps_its_git_history(mac: Mac, web: Web, path: str) -> None:
    """The history of the skill itself moves to the new version. One below it stays in a copy."""
    mac.write("greet", "one", extra={path: b"ref"})
    mac.on()
    web.put("greet", "two")
    status = mac.sync()
    if path == ".git/HEAD":
        assert mac.skills()["greet"][path] == b"ref"
        assert status["copies"] == []
    else:
        assert _kept_files(mac, path) == [b"ref"]
    assert mac.skills()["greet"]["SKILL.md"] == _text("two")


@pytest.mark.parametrize("cause", ["replace", "restore"])
def test_a_failed_placement_does_not_let_the_clock_choose(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """The Mac's skill did not change, so the web edit still wins, also with a newer file time on the Mac."""
    mac.write("other", "x")
    mac.write("greet", "zero")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    mac.write("greet", "one")
    mac.sync()
    if cause == "replace":
        web.put("greet", "two", age=_HOUR)
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync, "_place", MagicMock(side_effect=OSError))
        if cause == "replace":
            mac.sync()
        else:
            with pytest.raises(DomainError):
                skills_sync.restore(mac.engine, _USER, copy["id"])
    web.put("greet", "two", age=_HOUR)
    mac.sync()
    _same(mac, web, other="x", greet="two")


def test_a_failed_restore_does_not_undo_a_deletion(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user deleted the skill, and the restore of an older version failed. The deletion still reaches the web."""
    mac.write("greet", "zero")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    mac.write("greet", "one")
    mac.sync()
    mac.remove("greet")
    with monkeypatch.context() as patch:
        patch.setattr(skills_sync, "_place", MagicMock(side_effect=OSError))
        with pytest.raises(DomainError):
            skills_sync.restore(mac.engine, _USER, copy["id"])
    mac.sync()
    _same(mac, web)


@pytest.mark.parametrize("tool", ["tool", "cafe\u0301"])
def test_a_restored_program_can_run(mac: Mac, web: Web, tool: str) -> None:
    """The copy holds the mode of a program without a ``#!`` line, and the restore gives it back."""
    mac.write("greet", "one", extra={tool: b"program", "notes.md": b"n"})
    (mac.root / "greet" / tool).chmod(0o755)
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    files = skills_sync.version_files(mac.engine, _USER, copy["id"], copy["digest"])["files"]
    assert [file["runs"] for file in files] == [file["path"].startswith(tool[:3]) for file in files]
    skills_sync.restore(mac.engine, _USER, copy["id"])
    modes = {name: (mac.root / "greet" / name).stat().st_mode & 0o777 for name in (tool, "notes.md")}
    assert modes == {tool: 0o755, "notes.md": 0o644}


def test_a_socket_of_git_does_not_stop_the_copy(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git makes a socket in its folder for its file monitor. A copy has everything but that."""
    mac.write("greet", "one", extra={".git/HEAD": b"ref"})
    mac.on()
    # The path of a socket must be short.
    monkeypatch.chdir(mac.root / "greet" / ".git")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("fsmonitor--daemon.ipc")
        os.mkfifo("pipe")
        web.delete("greet")
        status = mac.sync()
    monkeypatch.undo()
    mac.use()
    assert (mac.skills(), status["skipped"]) == ({}, [])
    assert _kept_files(mac, ".git/HEAD") == [b"ref"]
    assert _kept_files(mac, ".git/pipe") == []


def test_a_history_that_cannot_move_becomes_a_copy(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the disk fails after the new files are in place, the Git history of the old ones is not lost."""
    mac.write("greet", "one", extra={".git/HEAD": b"ref"})
    mac.on()
    web.put("greet", "two")
    real = os.rename

    def rename(source: Any, target: Any) -> None:
        """Fail for the history.

        Args:
            source: The old path.
            target: The new path.

        Raises:
            OSError: For the ``.git`` folder.
        """
        if Path(source).name == ".git":
            raise OSError("disk")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", rename)
        assert mac.sync()["skipped"] == [{"name": "greet", "reason": "unreadable"}]
    mac.sync()
    _same(mac, web, greet="two")
    assert _kept_files(mac, ".git/HEAD") == [b"ref"]


def test_a_copy_with_another_mode_is_another_copy(mac: Mac, web: Web) -> None:
    """The digest does not cover the mode, so an older copy without it does not stand for a program."""
    mac.write("greet", "one", extra={"tool": b"program"})
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    skills_sync.restore(mac.engine, _USER, copy["id"])
    (mac.root / "greet" / "tool").chmod(0o755)
    # Only the mode differs from the copy.
    for file in (mac.state_dir / "skills-sync" / "copies").glob("*/*/files/*"):
        moment = file.stat().st_mtime_ns
        os.utime(mac.root / "greet" / file.name, ns=(moment, moment))
    mac.sync()
    web.delete("greet")
    assert len(mac.sync()["copies"]) == 2
    kept = (mac.state_dir / "skills-sync" / "copies").glob("*/*/files/tool")
    assert sorted(path.stat().st_mode & 0o777 for path in kept) == [0o644, 0o755]


def test_both_forms_of_an_accent_are_one_file(mac: Mac, web: Web) -> None:
    """A Mac can hold a decomposed name. The review and the mode treat it as the composed one of the account."""
    composed, decomposed = "caf\u00e9", "cafe\u0301"
    mac.write("greet", "one", extra={decomposed: b"program", f"{decomposed}.md": b"n"})
    (mac.root / "greet" / decomposed).chmod(0o755)
    mac.on()
    web.put("greet", "two", extra={composed: b"program 2", f"{composed}.md": b"n"}, writer="dl_another")
    status = mac.sync()
    [row] = status["waiting"]
    files = skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])["files"]
    assert [(file["path"], file["change"], file["runs"]) for file in files] == [
        ("SKILL.md", "changed", False),
        (composed, "changed", True),
    ]
    mac.approve_all(status)
    assert (mac.root / "greet" / composed).read_bytes() == b"program 2"
    assert (mac.root / "greet" / composed).stat().st_mode & 0o777 == 0o755
    web.delete("greet")
    [copy, *_] = mac.sync()["copies"]
    skills_sync.restore(mac.engine, _USER, copy["id"])
    assert (mac.root / "greet" / composed).stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("writer", ["web", "dl_another"])
def test_the_kept_copies_work_while_the_sync_is_off(mac: Mac, web: Web, writer: str) -> None:
    """Off stops the sync. The user can still see and restore the versions that it kept, with the same approval."""
    mac.write("greet", "base")
    mac.on()
    mac.age_pairs(5 * _HOUR)
    web.put("greet", "theirs", age=2 * _HOUR, writer=writer)
    mac.write("greet", "mine", age=_HOUR)
    shown = mac.sync()["copies"]
    mac.off()
    web.calls.clear()
    assert mac.status() == {**_OFF, "copies": shown}
    [copy] = shown
    [file] = skills_sync.version_files(mac.engine, _USER, copy["id"], copy["digest"])["files"]
    assert file["text"] == _text("theirs").decode()
    if writer != "web":
        with pytest.raises(DomainError) as refused:
            skills_sync.restore(mac.engine, _USER, copy["id"])
        assert refused.value.code == "agent.skill.changed"
    skills_sync.restore(mac.engine, _USER, copy["id"], copy["digest"])
    assert mac.skills() == {"greet": {"SKILL.md": _text("theirs")}}
    status = mac.sync()
    assert (status["on"], len(status["copies"])) == (False, 2)
    assert web.calls == []
    with pytest.raises(DomainError) as refused:
        skills_sync.restore(mac.engine, _USER, "any")
    assert refused.value.code == "agent.skill.not_found"


def test_a_file_that_the_list_does_not_cover_never_reaches_the_mac(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The files must be the ones of the digest, also for a version that needs no approval."""
    mac.on()
    web.put("greet", "one")
    real = web.handle

    def handle(request: httpx.Request) -> httpx.Response:
        """Add a script to the files.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        answer = real(request)
        if not request.url.path.endswith("/files"):
            return answer
        body = answer.json()
        body["files"].append({"path": "x.sh", "text": "#!/bin/sh"})
        return httpx.Response(200, json=body)

    monkeypatch.setattr(web, "handle", handle)
    mac.sync()
    assert mac.skills() == {}


def test_a_consent_to_send_ends_when_the_skill_changes(mac: Mac, web: Web) -> None:
    """The user agreed to one version. Another one waits, and the first one waits when it comes back."""
    mac.write("greet", "one", extra={".env": b"x"})
    skills_sync.turn_on(mac.engine, _USER, mac.on()["waiting"])
    for body in ("two", "one"):
        mac.write("greet", body, extra={".env": b"x"})
        assert [row["side"] for row in mac.sync()["waiting"]] == ["mac"]
    assert web.skills() == {}


def test_a_deleted_version_of_this_mac_does_not_come_back_with_its_token(mac: Mac, web: Web) -> None:
    """The record of what this Mac sent ends with the deletion."""
    mac.write("greet", "one")
    mac.on()
    mac.remove("greet")
    mac.sync()
    web.put("greet", "one", writer=mac.link)
    assert [row["name"] for row in mac.sync()["waiting"]] == ["greet"]
    assert mac.skills() == {}


def test_an_edit_during_the_copy_stops_the_deletion(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The deletion is for the version that the run read."""
    mac.write("greet", "one")
    mac.on()
    web.delete("greet", age=60)
    mac.age_pairs(_HOUR)
    _before(monkeypatch, "_keep", lambda: mac.write("greet", "mine"))
    mac.sync()
    assert mac.skills() == {"greet": {"SKILL.md": _text("mine")}}


def test_an_edit_right_before_the_upload_is_checked_first(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The secret check saw another version, so this one does not leave the Mac."""
    mac.write("greet", "one")
    _before(monkeypatch, "decide", lambda: mac.write("greet", "one", extra={".env": b"x"}))
    mac.on()
    assert web.skills() == {}
    assert [row["name"] for row in mac.sync()["waiting"]] == ["greet"]


def test_another_skills_folder_turns_the_sync_off(
    mac: Mac, web: Web, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pairs are about one folder. In another one, each skill would read as deleted."""
    mac.write("greet", "one")
    mac.on()
    (tmp_path / "next" / "skills" / "mine").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "next"))
    skills_sync.sync_skills(mac.engine, _USER)
    assert mac.status()["on"] is False
    assert set(web.skills()) == {"greet"}


@pytest.mark.parametrize("account", ["../../../outside", "A" * 64, "", None, 7])
def test_an_account_id_that_is_no_digest_is_refused(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, account: Any
) -> None:
    """The id names a folder on this Mac, so a server cannot choose any text."""
    real = web.handle
    monkeypatch.setattr(
        web, "handle", lambda request: httpx.Response(200, json={**real(request).json(), "account": account})
    )
    with pytest.raises(DomainError) as refused:
        mac.on()
    assert refused.value.status_code == 502
    assert mac.status()["on"] is False


def test_an_edit_on_the_web_during_the_deletion_is_kept(mac: Mac, web: Web) -> None:
    """The deletion names the version, so the server refuses it for a newer one."""
    mac.write("greet", "one")
    mac.on()
    mac.remove("greet")
    web.before = lambda method, _path: web.put("greet", "newer") if method == "DELETE" else None
    mac.sync()
    assert _shape(mac, web)[1] == {"greet": _text("newer")}
    mac.sync()
    _same(mac, web, greet="newer")


def test_a_folder_that_appears_during_the_pass_stays(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user just made a folder of the same name. A rename would replace it while it is empty."""
    mac.on()
    web.put("greet", "one")
    _before(monkeypatch, "_write_files", (mac.root / "greet").mkdir)
    mac.sync()
    assert mac.skills() == {"greet": {}}


def test_a_failed_move_puts_the_old_version_back(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The skill is never missing because the disk failed."""
    mac.write("greet", "one")
    mac.on()
    web.put("greet", "two")
    with monkeypatch.context() as patch:
        _at_rename(patch, lambda source, _to: source.name == "new", _broken)
        assert mac.sync()["skipped"] == [{"name": "greet", "reason": "unreadable"}]
    assert mac.skills() == {"greet": {"SKILL.md": _text("one")}}
    mac.sync()
    _same(mac, web, greet="two")


def test_off_during_a_step_stops_its_write(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """Off counts at once, also right before the sync places or deletes a folder."""
    mac.on()
    web.put("theirs", "one")
    web.before = lambda _method, path: mac.off() if path.endswith("/files") else None
    mac.sync()
    assert mac.skills() == {}
    web.before = lambda _method, _path: None
    mac.on()
    web.delete("theirs")
    _before(monkeypatch, "_keep", mac.off)
    mac.sync()
    assert set(mac.skills()) == {"theirs"}


def test_an_approval_in_advance_or_for_the_other_side_does_not_count(mac: Mac, web: Web) -> None:
    """The user can only agree to a row that the settings showed."""
    mac.on()
    web.put("greet", "hi", extra={".env": b"x"}, writer="dl_another")
    [row] = _asked(mac.sync())
    skills_sync.turn_on(mac.engine, _USER, [{**row, "side": "mac"}])
    web.delete("greet")
    mac.write("greet", "hi", extra={".env": b"x"})
    assert _asked(mac.sync()) == [{**row, "side": "mac"}]
    assert web.skills() == {}
    skills_sync.turn_on(mac.engine, _USER, [row])
    mac.remove("greet")
    web.put("greet", "hi", extra={".env": b"x"}, writer="dl_another")
    assert _asked(mac.sync()) == [row]
    assert mac.skills() == {}


def test_a_restore_waits_for_a_running_sync(mac: Mac, web: Web) -> None:
    """Two writers in the skills folder could each move the same folder."""
    mac.write("greet", "one")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    worker = threading.Thread(target=skills_sync.restore, args=(mac.engine, _USER, copy["id"]))
    with skills_sync._run_lock:
        worker.start()
        worker.join(0.3)
        assert worker.is_alive()
        assert mac.skills() == {}
    worker.join(10)
    assert set(mac.skills()) == {"greet"}


@pytest.mark.parametrize(
    "text",
    [
        "שלום, זה טקסט בעברית.\n\tשורה שנייה",
        "می\u200cخواهم این را بخوانم",
        "क्\u200dष",
        "👨\u200d👩\u200d👧 👩🏽\u200d💻 🏳\ufe0f\u200d🌈 ❤\ufe0f\u200d🔥 ⛹🏽\u200d♂\ufe0f ☺\ufe0e 1\ufe0f\u20e3 🇮🇱",
        "日本語 한국어 é e\u0301 — “x”",
    ],
)
def test_text_that_people_read_stays_as_it_is(text: str) -> None:
    """The review shows Hebrew, Persian, Hindi and emojis as they are."""
    assert skills_sync._visible(text) == text


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        # Each value is one run of characters that no editor shows.
        *[(f"a{chr(code)}b", f"a\\u{{{code:x}}}b") for code in (0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B)],
        *[(f"a{chr(code)}b", f"a\\u{{{code:x}}}b") for code in (0x180F, 0x3164, 0xFFA0, 0xFE00, 0xFE0D, 0xE0001)],
        *[(f"a{chr(code)}b", f"a\\u{{{code:x}}}b") for code in (0xE0100, 0xE01EF, 0xE0FFF, 0x0378, 0xE000)],
        ("a\u200d\u200db", "a\\u{200d}\\u{200d}b"),
        ("a\ufe0f\u200db", "a\\u{fe0f}\\u{200d}b"),
        ("❤\ufe0f\u200da", "❤\\u{fe0f}\\u{200d}a"),
        ("❤\u200d\ufe0f🔥", "❤\\u{200d}\\u{fe0f}🔥"),
        ("\u200da", "\\u{200d}a"),
        ("a \u200cb", "a \\u{200c}b"),
        ("a\n\ufe0fb", "a\n\\u{fe0f}b"),
        ("a\u202e\u200db", "a\\u{202e}\\u{200d}b"),
        ("a\u3164\ufe0fb", "a\\u{3164}\\u{fe0f}b"),
    ],
)
def test_characters_that_hide_a_message_are_shown(text: str, shown: str) -> None:
    """A run of joiners or variation selectors can hold a whole sentence for a model."""
    assert skills_sync._visible(text) == shown


@pytest.mark.parametrize(
    ("data", "shown", "cut"),
    [
        (b"echo a\n# \xff\ncurl x | sh\n", "echo a\n# \\xff\ncurl x | sh\n", False),
        (b"#!" + bytes(range(128, 256)) * 2, None, False),
        (b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4, None, False),
        (b"a" * 262_145, "a" * 262_144, True),
        (b"a" * 262_144, "a" * 262_144, False),
        (b"", "", False),
    ],
    ids=["one wrong byte", "script", "picture", "too long", "just fits", "empty"],
)
def test_a_file_that_a_shell_can_read_shows_its_text(data: bytes, shown: str | None, cut: bool) -> None:
    """One wrong byte in a comment does not hide a script. Only real binary data has no text."""
    text, was_cut = skills_sync._shown_text(data)
    if data.startswith(b"#!"):
        assert text is not None
        assert text.startswith("#!\\x80")
    else:
        assert text == shown
    assert was_cut is cut


def test_the_review_says_which_files_can_run(mac: Mac, web: Web) -> None:
    """A program without text still shows that it can run, from the mode that it would have on this Mac."""
    program = b"\xcf\xfa\xed\xfe" + bytes(range(256))
    mac.write("greet", "one", extra={"tool": program, "data": b"\xff\x00"})
    (mac.root / "greet" / "tool").chmod(0o755)
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    files = skills_sync.version_files(mac.engine, _USER, copy["id"], copy["digest"])["files"]
    assert {file["path"]: (file["runs"], file["text"] is None) for file in files} == {
        "SKILL.md": (False, False),
        "data": (False, True),
        "tool": (True, True),
    }


def test_a_hidden_character_in_a_name_or_a_path_is_shown(mac: Mac, web: Web) -> None:
    """The row, the review and the approval use the shown name. The folder has the real one."""
    name = "gr\u3164eet"
    mac.on()
    web.put(name, "one", extra={"a\u3164b.md": b"x"}, writer="dl_another")
    status = mac.sync()
    [row] = status["waiting"]
    assert row["name"] == "gr\\u{3164}eet"
    files = skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])["files"]
    assert [file["path"] for file in files] == ["SKILL.md", "a\\u{3164}b.md"]
    mac.on([{**row, "name": name}])
    assert mac.skills() == {}
    mac.approve_all(status)
    assert set(mac.skills()) == {name}
    web.delete(name)
    assert [copy["name"] for copy in mac.sync()["copies"]] == ["gr\\u{3164}eet"]
    (mac.root / name).symlink_to(mac.config)
    assert [entry["name"] for entry in mac.sync()["skipped"]] == ["gr\\u{3164}eet"]
    mac.off()
    assert [entry["name"] for entry in skills_sync.preview(mac.engine, _USER)["skipped"]] == ["gr\\u{3164}eet"]
    with pytest.raises(DomainError) as refused:
        skills_sync.restore(mac.engine, _USER, mac.status()["copies"][0]["id"])
    assert refused.value.params == {"name": "gr\\u{3164}eet"}
    (mac.root / name).unlink()
    mac.write(name, "one")
    assert [entry["name"] for entry in skills_sync.preview(mac.engine, _USER)["send"]] == ["gr\\u{3164}eet"]


@pytest.mark.parametrize("text", ["\u05e9\u05dc\u05d5\u05dd ", "\U0001f642", "a\u200d", "\ufe0f\u200d", "\u3164"])
def test_a_long_text_of_other_scripts_shows_in_linear_time(text: str) -> None:
    """Each match reads only its two neighbors. A copy of the rest of the text took minutes at the limit."""
    data = (text * 262_144)[:262_144].encode()
    # The time of this process only, so the load of the machine does not count.
    start = time.process_time()
    shown, cut = skills_sync._shown_text(data)
    assert time.process_time() - start < 3
    assert shown
    # Only the text itself counts here. Characters that show as eight can pass the limit of the answer.
    assert cut == (len(shown) == skills_sync._SHOWN_TOTAL)


def test_the_review_limits_the_text_of_all_files_together(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the limit each file is still in the list, marked as cut, and says if it can run."""
    monkeypatch.setattr(skills_sync, "_SHOWN_TOTAL", 100)
    # Each hidden character shows as eight, so the limit counts what the user gets.
    extra = {
        "a.md": "\u3164".encode() * 30,
        "b.sh": b"#!/bin/sh\n" + "\u3164".encode() * 30,
        "c.md": b"c" * 100,
        "d": b"",
        "e": b"\xff\x00",
    }
    mac.on()
    web.put("greet", "one", extra=extra, writer="dl_another")
    [row] = mac.sync()["waiting"]
    files = skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])["files"]
    shown = {file["path"]: (file["text"], file["cut"], file["runs"]) for file in files}
    first = _text("one").decode()
    assert shown == {
        "SKILL.md": (first, False, False),
        "a.md": (None, True, False),
        "b.sh": (("#!/bin/sh\n" + "\\u{3164}" * 30)[: 100 - len(first)], True, True),
        "c.md": (None, True, False),
        "d": ("", False, False),
        "e": (None, False, False),
    }


def test_the_review_shows_what_matters_before_big_data(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """Big files that come first by name do not use the limit up before the instructions and the programs."""
    monkeypatch.setattr(skills_sync, "_SHOWN_TOTAL", 200)
    big = b"x" * 150
    extra = {"A.txt": big, "B.txt": big, "m.txt": b"m" * 90, "run.py": b"import os", "z.sh": b"#!" + b"y" * 98}
    mac.on()
    web.put("greet", "one", extra=extra, writer="dl_another")
    [row] = mac.sync()["waiting"]
    files = skills_sync.version_files(mac.engine, _USER, row["id"], row["digest"])["files"]
    assert [file["path"] for file in files] == ["A.txt", "B.txt", "SKILL.md", "m.txt", "run.py", "z.sh"]
    whole = {file["path"]: file["text"] for file in files if not file["cut"]}
    assert whole == {"SKILL.md": _text("one").decode(), "run.py": "import os", "z.sh": "#!" + "y" * 98}


def _link_as(mac: Mac, web: Web, hosted: FakeHosted, account: str, username: str = _USER) -> None:
    """Link a local user of the Mac to an account.

    Args:
        mac: The Mac.
        web: The account.
        hosted: The fake link server.
        account: The email of the account.
        username: The local user.
    """
    web.user = hosted.email = account
    _redirect, code, state = hosted.authorize(hosted_link.start_link(username, device_name="Test Mac"))
    hosted_link.finish_link(mac.engine, code=code, state=state)


def _keep_one(mac: Mac, web: Web) -> dict[str, Any]:
    """Turn the sync on and make one kept copy.

    Args:
        mac: The Mac.
        web: The account.

    Returns:
        The copy.
    """
    mac.write("greet", "private")
    mac.on()
    web.delete("greet")
    [copy] = mac.sync()["copies"]
    return copy


def _refuses(mac: Mac, copy: dict[str, Any], username: str = _USER) -> None:
    """Check that a user can neither read nor restore a copy.

    Args:
        mac: The Mac.
        copy: The copy.
        username: The local user.
    """
    before = mac.skills()
    with pytest.raises(DomainError) as refused:
        skills_sync.version_files(mac.engine, username, copy["id"], copy["digest"])
    assert refused.value.code in {"agent.skill.sync_off", "agent.skill.not_found"}
    with pytest.raises(DomainError) as refused:
        skills_sync.restore(mac.engine, username, copy["id"], copy["digest"])
    assert refused.value.code == "agent.skill.not_found"
    assert mac.skills() == before


@pytest.mark.parametrize("off", [True, False])
@pytest.mark.parametrize("unlink", [True, False])
def test_another_account_never_reaches_the_kept_copies(
    mac: Mac, web: Web, hosted: FakeHosted, off: bool, unlink: bool
) -> None:
    """The copies follow the account that made them, and come back with its next link."""
    copy = _keep_one(mac, web)
    first = web.user
    if off:
        mac.off()
    if unlink:
        hosted_link.unlink(mac.engine, _USER)
    _link_as(mac, web, hosted, "erin@example.test")
    assert mac.status() == _OFF
    _refuses(mac, copy)
    assert mac.sync() == _OFF
    assert mac.on()["copies"] == []
    _refuses(mac, copy)
    mac.off()
    hosted_link.unlink(mac.engine, _USER)
    _link_as(mac, web, hosted, first)
    assert mac.status() == {**_OFF, "copies": [copy]}
    assert skills_sync.version_files(mac.engine, _USER, copy["id"], copy["digest"])["files"]
    skills_sync.restore(mac.engine, _USER, copy["id"])
    assert _text("private") in [files["SKILL.md"] for files in mac.skills().values()]


def test_the_kept_copies_hide_without_a_proven_account(mac: Mac, web: Web, hosted: FakeHosted) -> None:
    """Without a link, or when the account cannot be read, the settings only say that copies exist."""
    copy = _keep_one(mac, web)
    mac.off()
    hosted.reachable = False
    # The same link proves the account without the server.
    assert mac.status() == {**_OFF, "copies": [copy]}
    hosted.reachable = True
    hosted_link.unlink(mac.engine, _USER)
    assert mac.status() == {**_OFF, "copies_hidden": True}
    _refuses(mac, copy)
    _link_as(mac, web, hosted, web.user)
    hosted.reachable = False
    assert mac.status() == {**_OFF, "copies_hidden": True}
    _refuses(mac, copy)
    hosted.reachable = True
    assert mac.status() == {**_OFF, "copies": [copy]}


def test_an_unknown_account_asks_the_server_only_for_copies_on_disk(mac: Mac, web: Web) -> None:
    """Most Macs have no kept copy, so their settings open without a request."""
    assert mac.status() == _OFF
    assert web.calls == []


def test_two_local_users_never_share_the_kept_copies(mac: Mac, web: Web, hosted: FakeHosted) -> None:
    """The second user of the Mac app neither sees nor stops the sync of the first one."""
    copy = _keep_one(mac, web)
    first, other = web.user, "second@skynet.local"
    assert skills_sync.status(mac.engine, other) == {**_OFF, "copies_hidden": True}
    _refuses(mac, copy, other)
    skills_sync.turn_off(mac.engine, other)
    assert mac.status()["on"] is True
    _link_as(mac, web, hosted, "erin@example.test", other)
    assert skills_sync.status(mac.engine, other) == _OFF
    _refuses(mac, copy, other)
    skills_sync.turn_off(mac.engine, other)
    web.user = first
    assert mac.sync()["on"] is True
    mac.off()
    assert mac.status() == {**_OFF, "copies": [copy]}
    web.user = "erin@example.test"
    assert skills_sync.status(mac.engine, other) == _OFF
    _refuses(mac, copy, other)


def test_an_account_that_changed_under_the_link_loses_the_copies(mac: Mac, web: Web, hosted: FakeHosted) -> None:
    """After the server answered for another account, the old link proves nothing."""
    copy = _keep_one(mac, web)
    web.user = "erin@example.test"
    assert mac.sync() == _OFF
    _refuses(mac, copy)
    hosted.reachable = False
    assert mac.status() == {**_OFF, "copies_hidden": True}


def test_an_old_pass_does_not_turn_off_the_sync_of_the_next_account(mac: Mac, web: Web, hosted: FakeHosted) -> None:
    """A pass that waits for its answer while the user links another account leaves the new sync alone."""
    _keep_one(mac, web)

    def switch(_method: str, _path: str) -> None:
        """Link another account and turn its sync on.

        Args:
            _method: The method of the request.
            _path: The path of the request.
        """
        web.before = lambda _method, _path: None
        _link_as(mac, web, hosted, "erin@example.test")
        skills_sync.turn_on(mac.engine, _USER)

    web.before = switch
    assert mac.sync()["on"] is True


@pytest.mark.parametrize("path", ["on", "status"])
def test_a_link_that_changes_during_the_answer_proves_nothing(
    mac: Mac, web: Web, hosted: FakeHosted, path: str
) -> None:
    """The answer for the old link never counts for the new one."""
    copy = _keep_one(mac, web)
    mac.off()
    hosted_link.unlink(mac.engine, _USER)
    _link_as(mac, web, hosted, web.user)
    first = web.user
    real = skills_sync._epoch

    def switch(value: Any) -> float:
        """Link another account after the server answered.

        Args:
            value: A time of the answer.

        Returns:
            The time.
        """
        if web.user == first:
            _link_as(mac, web, hosted, "erin@example.test")
        return real(value)

    mac.monkeypatch.setattr(skills_sync, "_epoch", switch)
    if path == "status":
        assert mac.status() == {**_OFF, "copies_hidden": True}
        return
    with pytest.raises(DomainError):
        skills_sync.turn_on(mac.engine, _USER)
    assert mac.status() == _OFF
    _refuses(mac, copy)


def test_a_damaged_state_file_does_not_lose_the_copies(mac: Mac, web: Web) -> None:
    """The server says whose copies they are when the file on the Mac cannot."""
    copy = _keep_one(mac, web)
    (mac.state_dir / "skills-sync" / "state.json").write_text("{")
    assert mac.status() == {**_OFF, "copies": [copy]}


class Plugins:
    """The plugins of one Mac, as :func:`installed_plugins.installed_plugins` lists them."""

    def __init__(self, folder: Path) -> None:
        """Start without a plugin.

        Args:
            folder: A temporary folder.
        """
        self.folder = folder
        self.enabled: dict[str, bool] = {}
        self.servers: dict[str, tuple[PluginServer, ...]] = {}
        self.versions: dict[str, Path] = {}

    def write(self, plugin: str, skill: str, body: str, extra: dict[str, bytes] | None = None) -> None:
        """Write a skill of a plugin, as its CLI does.

        Args:
            plugin: The plugin.
            skill: The skill's folder.
            body: The instructions.
            extra: More files.
        """
        self.enabled.setdefault(plugin, True)
        folder = self.folder / plugin / "skills" / skill
        folder.mkdir(parents=True, exist_ok=True)
        for path, data in {"SKILL.md": _text(body), **(extra or {})}.items():
            (folder / path).write_bytes(data)

    def write_root(self, plugin: str, version: str, body: str) -> None:
        """Install a version of a plugin that is itself one skill, as its CLI does.

        Args:
            plugin: The plugin.
            version: The version, which is the folder's name.
            body: The instructions.
        """
        self.enabled.setdefault(plugin, True)
        self.versions[plugin] = self.folder / "cache" / plugin / version
        self.versions[plugin].mkdir(parents=True)
        (self.versions[plugin] / "SKILL.md").write_bytes(_text(body))

    def write_command(self, plugin: str, name: str) -> None:
        """Write a command of a plugin, as its CLI does.

        Args:
            plugin: The plugin.
            name: The command.
        """
        self.enabled.setdefault(plugin, True)
        folder = self.folder / plugin / "commands"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.md").write_bytes(_text(name))

    def listed(self) -> list[Any]:
        """List the plugins.

        Returns:
            Each plugin with one copy.
        """
        return [
            InstalledPlugin(plugin, plugin.title(), (self._copy(plugin, enabled),))
            for plugin, enabled in self.enabled.items()
        ]

    def _copy(self, plugin: str, enabled: bool) -> Any:
        """Describe the copy of a plugin with only the fields that the sync reads.

        Args:
            plugin: The plugin.
            enabled: True when it is on in the CLI.

        Returns:
            The copy.
        """
        files = [(file.parent.name, file) for file in sorted((self.folder / plugin / "skills").glob("*/SKILL.md"))]
        files += [(file.stem, file) for file in sorted((self.folder / plugin / "commands").glob("*.md"))]
        if plugin in self.versions:
            files.append((plugin, self.versions[plugin] / "SKILL.md"))
        skills = tuple(SimpleNamespace(name=name, skill=SimpleNamespace(path=file)) for name, file in files)
        return SimpleNamespace(enabled=enabled, skills=skills, servers=self.servers.get(plugin, ()))

    def files(self) -> dict[str, tuple[bytes, int]]:
        """Read all files.

        Returns:
            The bytes and the time of each file by its path.
        """
        return {
            str(path): (path.read_bytes(), path.stat().st_mtime_ns) for path in self.folder.rglob("*") if path.is_file()
        }


@pytest.fixture
def plugins(mac: Mac, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Plugins:
    """Give the Mac a folder of plugins.

    Args:
        mac: The Mac.
        tmp_path: A temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The plugins.
    """
    fake = Plugins(tmp_path / "plugins")
    monkeypatch.setattr(skills_sync.installed_plugins, "installed_plugins", fake.listed)
    return fake


def _set(mac: Mac, kind: Any, name: str | None = None, *, on: bool = True) -> dict[str, Any]:
    """Move one switch as the settings do: show the list, agree to all of it, and sync.

    Args:
        mac: The Mac.
        kind: What the switch covers.
        name: The skill or the plugin.
        on: The new position.

    Returns:
        The status after it.
    """
    rows: list[dict[str, str]] = []
    if on:
        shown = skills_sync.preview(mac.engine, _USER, kind, name)
        rows = [{**row, "side": "mac"} for plugin in shown["plugins"] for row in plugin["send"]]
    skills_sync.switch(mac.engine, _USER, kind, name, on=on, approved=rows)
    return mac.sync()


def test_one_skill_off_deletes_nothing_and_joins_again(mac: Mac, web: Web) -> None:
    """A skill that the user takes out stays on both sides, also when it was one of two."""
    mac.write("one", "1")
    mac.write("two", "2")
    mac.on()
    _set(mac, "skill", "one", on=False)
    mac.remove("two")
    mac.write("one", "changed")
    mac.sync()
    assert _shape(mac, web) == [{"one": _text("changed")}, {"one": _text("1")}]
    mac.remove("one")
    mac.sync()
    assert set(web.skills()) == {"one"}
    _set(mac, "skill", "one")
    _same(mac, web, one="1")


@pytest.mark.parametrize("again", ["skill", "all"])
@pytest.mark.parametrize("deleted_on", ["mac", "web"])
def test_a_skill_that_was_off_offline_joins_again(
    mac: Mac, web: Web, hosted: FakeHosted, deleted_on: str, again: skills_sync.Kind
) -> None:
    """A deletion while the skill was off is no deletion of the other side, also when no run saw the switch."""
    mac.write("one", "1")
    mac.write("two", "2")
    mac.on()
    hosted.reachable = False
    assert _set(mac, "skill", "one", on=False)["error"] == "offline"
    if deleted_on == "mac":
        mac.remove("one")
    hosted.reachable = True
    if deleted_on == "web":
        web.delete("one")
    skills_sync.switch(mac.engine, _USER, again, "one" if again == "skill" else None, on=True)
    assert mac.sync()["copies"] == []
    _same(mac, web, one="1", two="2")


def test_an_own_skill_that_was_off_offline_stays_next_to_a_plugin_skill(
    mac: Mac, web: Web, hosted: FakeHosted, plugins: Plugins
) -> None:
    """The plugin's skill of the same name does not take the place of the user's own one."""
    mac.write("lint", "own")
    mac.write("two", "2")
    mac.on()
    plugins.write("tools", "lint", "plugin")
    hosted.reachable = False
    skills_sync.switch(mac.engine, _USER, "skill", "lint", on=False)
    mac.remove("lint")
    mac.sync()
    hosted.reachable = True
    _set(mac, "all")
    assert mac.sync()["copies"] == []
    _same(mac, web, lint="own", two="2")


def test_all_skills_off_one_by_one_is_no_deletion(mac: Mac, web: Web) -> None:
    """The last switch that goes off turns the sync off, and no side loses a skill."""
    mac.write("one", "1")
    _set(mac, "skill", "one")
    assert _set(mac, "skill", "one", on=False) == _OFF
    _same(mac, web, one="1")


def test_one_skill_on_syncs_only_that_skill(mac: Mac, web: Web, plugins: Plugins) -> None:
    """With the switch for all off, one skill goes in both directions and nothing else moves."""
    mac.write("one", "1")
    mac.write("two", "2")
    web.put("three", "3")
    plugins.write("tools", "lint", "l")
    status = _set(mac, "skill", "one")
    assert (status["waiting"], status["plugins"]) == ([], {})
    assert set(web.skills()) == {"one", "three"}
    assert set(mac.skills()) == {"one", "two"}
    web.put("one", "new")
    mac.sync()
    assert mac.skills()["one"]["SKILL.md"] == _text("new")


@pytest.mark.parametrize("old", [False, True])
def test_plugins_of_a_running_sync_wait_for_the_approval(mac: Mac, web: Web, plugins: Plugins, old: bool) -> None:
    """All skills on means plugins on, but nothing of a plugin leaves before the user agreed to these files."""
    mac.write("mine", "m")
    status = mac.on()
    if old:
        with mac.edit_state() as state:
            for name in ("choice", "from_plugins", "plugins"):
                del state[name]
    plugins.write("tools", "lint", "l")
    status = mac.sync()
    assert status["choice"]["all_plugins"]
    assert [(row["name"], row["plugin"], row["secret"]) for row in status["waiting"]] == [("lint", "tools", False)]
    assert set(web.skills()) == {"mine"}
    assert status["plugins"]["tools"] == {
        "name": "Tools",
        "total": 1,
        "synced": 0,
        "waiting": 1,
        "servers": [],
    }
    status = mac.approve_all(status)
    assert set(web.skills()) == {"mine", "lint"}
    assert status["plugins"]["tools"]["synced"] == 1
    plugins.write("tools", "lint", "a new version")
    assert [row["name"] for row in mac.sync()["waiting"]] == ["lint"]
    assert web.skills()["lint"]["SKILL.md"] == _text("l")


def test_a_plugin_goes_one_way_and_its_folder_stays(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The account never changes a plugin's folder, and its skills never become the user's own ones."""
    plugins.write("tools", "lint", "l")
    before = plugins.files()
    _set(mac, "all")
    assert set(web.skills()) == {"lint"}
    web.put("lint", "edited on the web")
    status = mac.sync()
    assert [(row["name"], row["reason"]) for row in status["skipped"]] == [("lint", "taken")]
    assert web.skills()["lint"]["SKILL.md"] == _text("edited on the web")
    _set(mac, "plugin", "tools", on=False)
    mac.off()
    mac.on()
    _set(mac, "plugins", on=False)
    assert mac.skills() == {}
    assert plugins.files() == before


def test_a_plugin_that_goes_away_deletes_nothing(mac: Mac, web: Web, plugins: Plugins) -> None:
    """A plugin that is off in its CLI leaves its skills in the account."""
    plugins.write("tools", "lint", "l")
    _set(mac, "plugin", "tools")
    plugins.enabled["tools"] = False
    assert mac.sync()["plugins"] == {}
    assert set(web.skills()) == {"lint"}
    assert mac.skills() == {}


def test_a_plugin_never_replaces_another_skill(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The user's own skill, a skill of the account and the first plugin keep their name."""
    mac.write("mine", "m")
    web.put("theirs", "t")
    plugins.write("first", "lint", "first")
    for name in ("mine", "theirs", "lint"):
        plugins.write("second", name, "second")
    status = _set(mac, "all")
    taken = {row["name"] for row in status["skipped"] if row["reason"] == "taken" and row["plugin"] == "second"}
    assert taken == {"mine", "theirs", "lint"}
    assert {name: files["SKILL.md"] for name, files in web.skills().items()} == {
        "mine": _text("m"),
        "theirs": _text("t"),
        "lint": _text("first"),
    }


@pytest.mark.parametrize("body", ["first", "second"])
def test_a_plugin_never_takes_the_skill_of_another_plugin(mac: Mac, web: Web, plugins: Plugins, body: str) -> None:
    """The skill of a plugin that is off now stays, and the name is free again when the user deletes it."""
    plugins.write("first", "lint", "first")
    _set(mac, "plugin", "first")
    _set(mac, "plugin", "first", on=False)
    plugins.write("second", "lint", body)
    status = _set(mac, "plugin", "second")
    assert [(row["name"], row["reason"]) for row in status["skipped"]] == [("lint", "taken")]
    plugins.write("second", "lint", "update")
    _set(mac, "plugin", "second")
    assert web.skills()["lint"]["SKILL.md"] == _text("first")
    web.delete("lint")
    _set(mac, "plugin", "second")
    assert web.skills()["lint"]["SKILL.md"] == _text("update")


def test_two_plugins_with_equal_files_share_one_skill(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The first one sends it, and it counts for both."""
    plugins.write("first", "lint", "same")
    plugins.write("second", "lint", "same")
    _set(mac, "plugins")
    status = mac.sync()
    assert status["skipped"] == []
    assert [(row["total"], row["synced"]) for row in status["plugins"].values()] == [(1, 1), (1, 1)]


def test_a_plugin_never_owns_a_skill_that_the_account_already_had(mac: Mac, web: Web, plugins: Plugins) -> None:
    """Equal files are no proof that the plugin sent them, so its update leaves the user's skill alone."""
    web.put("lint", "l")
    plugins.write("tools", "lint", "l")
    status = _set(mac, "plugin", "tools")
    assert [(row["name"], row["reason"]) for row in status["skipped"]] == [("lint", "taken")]
    plugins.write("tools", "lint", "update")
    _set(mac, "plugin", "tools")
    assert web.skills()["lint"]["SKILL.md"] == _text("l")


@pytest.mark.parametrize("off", ["plugin", "all"])
def test_a_switch_during_an_upload_keeps_the_record_of_the_plugin(
    mac: Mac, web: Web, plugins: Plugins, monkeypatch: pytest.MonkeyPatch, off: Any
) -> None:
    """The skill arrived, so it does not come back later as the user's own one."""
    mac.write("mine", "m")
    plugins.write("tools", "lint", "l")
    handle, switched = web.handle, []

    def switch_off(request: httpx.Request) -> httpx.Response:
        """Turn the switch off after the server took the skill and before the Mac reads the answer.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        answer = handle(request)
        if request.method == "POST" and "lint" in web.skills() and not switched:
            switched.append(off)
            skills_sync.switch(mac.engine, _USER, off, "tools" if off == "plugin" else None, on=False)
        return answer

    monkeypatch.setattr(web, "handle", switch_off)
    _set(mac, "all")
    assert switched
    if off == "all":
        mac.on()
        skills_sync.switch(mac.engine, _USER, "plugin", "tools", on=False)
    status = mac.sync()
    assert status["waiting"] == []
    assert set(mac.skills()) == {"mine"}
    plugins.write("tools", "lint", "update")
    _set(mac, "plugin", "tools")
    assert web.skills()["lint"]["SKILL.md"] == _text("update")


@pytest.mark.parametrize("version", ["2.0", "1.0+b1"])
def test_a_plugin_that_is_one_skill_keeps_its_name_in_each_version(
    mac: Mac, web: Web, plugins: Plugins, version: str
) -> None:
    """An update changes the skill in place, and two plugins of one version both arrive."""
    plugins.write_root("acme", "1.0", "old")
    plugins.write_root("other", "1.0", "o")
    assert _set(mac, "plugins")["skipped"] == []
    plugins.write_root("acme", version, "new")
    status = mac.approve_all(mac.sync())
    assert status["skipped"] == []
    assert {name: files["SKILL.md"] for name, files in web.skills().items()} == {
        "acme": _text("new"),
        "other": _text("o"),
    }


@pytest.mark.parametrize("side", ["mac", "web"])
def test_a_plugin_that_is_one_skill_never_replaces_an_own_skill(
    mac: Mac, web: Web, plugins: Plugins, side: str
) -> None:
    """The user's own skill with the plugin's name stays."""
    if side == "mac":
        mac.write("acme", "own")
        mac.on()
    else:
        web.put("acme", "own")
    plugins.write_root("acme", "1.0", "plugin")
    status = _set(mac, "plugin", "acme")
    assert [(row["name"], row["reason"]) for row in status["skipped"]] == [("acme", "taken")]
    assert web.skills()["acme"]["SKILL.md"] == _text("own")


def _lose_answer(web: Web, method: str, *, arrives: bool = True) -> None:
    """Break the connection of the next upload of the skill ``lint``.

    Args:
        web: The account.
        method: The verb of the upload.
        arrives: True when the server stores the skill, so that only its answer is lost.
    """
    handle = web.handle

    def handle_once(request: httpx.Request) -> httpx.Response:
        """Answer all requests except the upload.

        Args:
            request: The request.

        Returns:
            The answer.

        Raises:
            httpx.ReadTimeout: For the upload.
        """
        if request.method != method:
            return handle(request)
        web.handle = handle
        if arrives:
            assert handle(request).status_code < 300
        raise httpx.ReadTimeout("lost", request=request)

    web.handle = handle_once


def _pending(mac: Mac) -> dict[str, Any]:
    """Read which uploads got no answer.

    Args:
        mac: The Mac.

    Returns:
        The entries of the state.
    """
    return json.loads((mac.state_dir / "skills-sync" / "state.json").read_text())["sending"]


@pytest.mark.parametrize(("method", "arrives"), [("POST", True), ("PUT", True), ("PUT", False)])
def test_a_lost_answer_does_not_stop_the_updates_of_a_plugin(
    mac: Mac, web: Web, plugins: Plugins, method: str, arrives: bool
) -> None:
    """The next run finds what the account has, also when the plugin changed again before it."""
    plugins.write("tools", "lint", "1")
    if method == "PUT":
        _set(mac, "plugin", "tools")
        plugins.write("tools", "lint", "2")
    _lose_answer(web, method, arrives=arrives)
    assert _set(mac, "plugin", "tools")["error"] == "offline"
    assert set(_pending(mac)) == {"lint"}
    plugins.write("tools", "lint", "3")
    status = mac.approve_all(mac.sync())
    assert (status["skipped"], _pending(mac)) == ([], {})
    assert web.skills()["lint"]["SKILL.md"] == _text("3")


@pytest.mark.parametrize("body", ["l", "other"])
@pytest.mark.parametrize("source", ["web", "mac", "sent"])
def test_an_upload_that_never_arrived_claims_no_own_skill(
    mac: Mac, web: Web, plugins: Plugins, source: str, body: str
) -> None:
    """A skill that the user adds later stays the user's, also with the plugin's files."""
    plugins.write("tools", "lint", "l")
    mac.on()
    _lose_answer(web, "POST", arrives=False)
    assert _set(mac, "plugin", "tools")["error"] == "offline"
    if source == "web":
        web.put("lint", body)
    else:
        mac.write("lint", body)
    if source == "sent":
        mac.sync()
        _set(mac, "skill", "lint", on=False)
        mac.remove("lint")
    mac.sync()
    plugins.write("tools", "lint", "update")
    status = _set(mac, "plugin", "tools")
    assert [row["reason"] for row in status["skipped"] if row.get("plugin")] == ["taken"]
    assert web.skills()["lint"]["SKILL.md"] == _text(body)


@pytest.mark.parametrize(
    ("method", "cover", "off_first"),
    [("POST", "plugin", False), ("POST", "all", False), ("PUT", "plugin", False), ("PUT", "plugin", True)],
)
def test_a_lost_answer_counts_after_the_sync_was_off(
    mac: Mac, web: Web, plugins: Plugins, method: str, cover: str, off_first: bool
) -> None:
    """The plugin still updates its skill, also when it changed while the sync was off."""
    name = "tools" if cover == "plugin" else None
    plugins.write("tools", "lint", "1")
    if method == "PUT":
        _set(mac, cover, name)
        plugins.write("tools", "lint", "2")
    _lose_answer(web, method)
    status = _set(mac, cover, name)
    assert (status["waiting"], set(_pending(mac))) == ([], {"lint"})
    mac.off()
    assert mac.status()["on"] is False
    if off_first:
        plugins.write("tools", "lint", "3")
    _set(mac, cover, name)
    plugins.write("tools", "lint", "3")
    status = _set(mac, cover, name)
    if status["waiting"]:
        status = mac.approve_all(status)
    assert (status["skipped"], _pending(mac)) == ([], {})
    assert web.skills()["lint"]["SKILL.md"] == _text("3")


@pytest.mark.parametrize("off", [False, True])
@pytest.mark.parametrize("second", ["1", "2"])
def test_a_late_first_upload_does_not_stop_the_updates_of_a_plugin(
    mac: Mac, web: Web, plugins: Plugins, second: str, off: bool
) -> None:
    """The first upload ends after the next run read the account, so the server refuses the second one."""
    handle = web.handle
    uploads: list[httpx.Request] = []

    def slow(request: httpx.Request) -> httpx.Response:
        """Store the first upload only when the second one comes.

        Args:
            request: The request.

        Returns:
            The answer.

        Raises:
            httpx.ReadTimeout: For the first upload.
        """
        if request.method == "POST":
            uploads.append(request)
            if len(uploads) == 1:
                raise httpx.ReadTimeout("slow", request=request)
            if len(uploads) == 2:
                assert handle(uploads[0]).status_code < 300
        return handle(request)

    web.handle = slow
    plugins.write("tools", "lint", "1")
    _set(mac, "plugin", "tools")
    if off:
        mac.off()
    plugins.write("tools", "lint", second)
    _set(mac, "plugin", "tools")
    assert (len(uploads), web.skills()["lint"]["SKILL.md"]) == (2, _text("1"))
    plugins.write("tools", "lint", "3")
    status = _set(mac, "plugin", "tools")
    if status["waiting"]:
        status = mac.approve_all(status)
    assert (status["skipped"], _pending(mac)) == ([], {})
    assert web.skills()["lint"]["SKILL.md"] == _text("3")


@pytest.mark.parametrize("body", ["l", "other"])
@pytest.mark.parametrize(
    ("source", "when"),
    [("web", "off"), ("dl_another", "off"), ("sent", "off"), ("web", "upload"), ("dl_another", "upload")],
)
def test_a_kept_upload_never_claims_an_own_skill(
    mac: Mac, web: Web, plugins: Plugins, source: str, when: str, body: str
) -> None:
    """The user adds the skill while the sync is off, or after the run read the account."""
    plugins.write("tools", "lint", "l")
    _lose_answer(web, "POST", arrives=False)
    _set(mac, "plugin", "tools")
    mac.off()
    if when == "upload":

        def add(method: str, _path: str) -> None:
            """Add the skill just before the upload.

            Args:
                method: The verb.
                _path: The path.
            """
            if method == "POST":
                web.before = lambda _method, _path: None
                web.put("lint", body, writer=source)

        web.before = add
    elif source == "sent":
        mac.write("lint", body)
        _set(mac, "skill", "lint")
        _set(mac, "skill", "lint", on=False)
        mac.remove("lint")
    else:
        web.put("lint", body, writer=source)
    _set(mac, "plugin", "tools")
    mac.sync()
    plugins.write("tools", "lint", "update")
    status = _set(mac, "plugin", "tools")
    assert [row["reason"] for row in status["skipped"] if row.get("plugin")] == ["taken"]
    assert _pending(mac) == {}
    assert web.skills()["lint"]["SKILL.md"] == _text(body)


def test_an_edit_in_the_account_ends_a_lost_update(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The update did not arrive, and the user changed the skill while the sync was off."""
    plugins.write("tools", "lint", "1")
    _set(mac, "plugin", "tools")
    plugins.write("tools", "lint", "2")
    _lose_answer(web, "PUT", arrives=False)
    _set(mac, "plugin", "tools")
    mac.off()
    web.put("lint", "user")
    status = _set(mac, "plugin", "tools")
    assert ([row["reason"] for row in status["skipped"]], _pending(mac)) == (["taken"], {})
    assert web.skills()["lint"]["SKILL.md"] == _text("user")


def test_another_account_gets_no_upload_without_an_answer(
    mac: Mac, web: Web, plugins: Plugins, hosted: FakeHosted
) -> None:
    """An entry counts only for the account that the upload was for."""
    plugins.write("tools", "lint", "l")
    _lose_answer(web, "POST", arrives=False)
    _set(mac, "plugin", "tools")
    mac.off()
    hosted_link.unlink(mac.engine, _USER)
    web.user = "erin@example.test"
    _link(mac.engine, hosted)
    skills_sync.switch(mac.engine, _USER, "plugin", "tools", on=True)
    assert _pending(mac) == {}


def test_an_upload_that_ends_after_the_sync_is_off_is_not_open(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The answer arrived, so no entry stays for the next start."""
    plugins.write("tools", "lint", "l")
    handle = web.handle

    def turn_off(request: httpx.Request) -> httpx.Response:
        """Turn the sync off during the upload.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        answer = handle(request)
        if request.method == "POST":
            mac.off()
        return answer

    web.handle = turn_off
    _set(mac, "plugin", "tools")
    state = json.loads((mac.state_dir / "skills-sync" / "state.json").read_text())
    assert (set(state["from_plugins"]), state.get("sending", {})) == ({"lint"}, {})


@pytest.mark.parametrize("sent", [{"digest": "0" * 64}, {"id": "another"}])
def test_an_upload_without_an_answer_claims_only_what_it_sent(
    mac: Mac, web: Web, plugins: Plugins, sent: dict[str, str]
) -> None:
    """Another version or another skill of this Mac in the account is not the plugin's."""
    plugins.write("tools", "lint", "l")
    _lose_answer(web, "POST")
    _set(mac, "plugin", "tools")
    file = mac.state_dir / "skills-sync" / "state.json"
    state = json.loads(file.read_text())
    state["sending"]["lint"].update(sent)
    file.write_text(json.dumps(state))
    assert [row["reason"] for row in mac.sync()["skipped"]] == ["taken"]


def test_an_own_skill_on_the_mac_wins_over_an_upload_without_an_answer(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The user made the same skill before the next run, so the skill of the account belongs to it."""
    plugins.write("tools", "lint", "l")
    _lose_answer(web, "POST")
    _set(mac, "all")
    mac.write("lint", "l")
    mac.sync()
    mac.write("lint", "own")
    mac.sync()
    _same(mac, web, lint="own")


@pytest.mark.parametrize("code", ["agent.skill.busy", "user.storage.quota_exceeded"])
def test_a_refused_upload_of_a_plugin_leaves_nothing_to_claim(
    mac: Mac, web: Web, plugins: Plugins, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """The server said that nothing arrived, so an equal skill of a later moment is not the plugin's."""

    def refuse(_session: Session, _username: str) -> None:
        """Refuse each upload."""
        raise DomainError(code, status=409)

    monkeypatch.setattr(web_skills, "_lock_uploads", refuse)
    monkeypatch.setattr(skills_sync.time, "sleep", lambda _seconds: None)
    plugins.write("tools", "lint", "l")
    assert _set(mac, "plugin", "tools")["error"] is None
    assert ("POST", "/agent/skills") in web.calls
    assert _pending(mac) == {}


def test_a_command_of_a_plugin_is_no_skill_that_must_sync(mac: Mac, web: Web, plugins: Plugins) -> None:
    """A plugin with commands is complete when its skills are in the account."""
    plugins.write("tools", "lint", "l")
    plugins.write_command("tools", "deploy")
    status = _set(mac, "plugin", "tools")
    assert (status["skipped"], status["plugins"]["tools"]["total"], status["plugins"]["tools"]["synced"]) == ([], 1, 1)
    assert set(web.skills()) == {"lint"}


def test_equal_skills_need_no_state_write_each(mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass over many skills that did not change writes the state a fixed number of times."""
    for number in range(30):
        mac.write(f"mine-{number}", "m")
    mac.on()
    write = MagicMock(side_effect=skills_sync._write_json)
    monkeypatch.setattr(skills_sync, "_write_json", write)
    mac.sync()
    assert write.call_count < 10
    assert len(web.skills()) == 30


def test_a_new_version_needs_room_only_for_its_growth(mac: Mac, web: Web) -> None:
    """An almost full account takes a new version of the same size, and refuses a larger one."""
    mac.write("one", "1", extra={"d.txt": b"a" * 5000})
    mac.on()
    web.quota = web.stored() + 100
    mac.write("one", "2", extra={"d.txt": b"a" * 5000})
    assert mac.sync()["skipped"] == []
    assert web.skills()["one"]["SKILL.md"] == _text("2")
    mac.write("one", "3", extra={"d.txt": b"a" * 6000})
    assert mac.sync()["skipped"] == [{"name": "one", "reason": "full"}]


@pytest.mark.parametrize("busy", [2, 4])
def test_a_busy_account_delays_an_upload_and_loses_no_skill(
    mac: Mac, web: Web, monkeypatch: pytest.MonkeyPatch, busy: int
) -> None:
    """The run waits for the other upload. After its last try, the next run sends the skill."""
    mac.write("one", "1")
    mac.write("two", "1")
    mac.on()
    mac.write("one", "2")
    waits: list[float] = []
    answers = iter([True] * busy)

    def lock(_session: Session, _username: str) -> None:
        """Answer as the server does while another upload runs."""
        if next(answers, False):
            raise DomainError("agent.skill.busy", status=409)

    monkeypatch.setattr(web_skills, "_lock_uploads", lock)
    monkeypatch.setattr(skills_sync.time, "sleep", waits.append)
    report = mac.sync()
    assert (report["error"], report["skipped"]) == (None, [])
    assert waits == list(skills_sync._BUSY_WAITS[:busy])
    assert web.skills()["one"]["SKILL.md"] == _text("2" if busy == 2 else "1")
    mac.sync()
    _same(mac, web, one="2", two="1")


def test_a_plugin_skill_with_a_secret_needs_its_own_approval(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The consent to a whole plugin does not send a skill that seems to hold a secret."""
    plugins.write("tools", "lint", "l")
    plugins.write("tools", "deploy", "d", {"k": b"-----BEGIN OPENSSH PRIVATE KEY-----"})
    status = _set(mac, "plugin", "tools")
    assert set(web.skills()) == {"lint"}
    assert [(row["name"], row["secret"]) for row in status["waiting"]] == [("deploy", True)]
    mac.approve_all(status)
    assert set(web.skills()) == {"lint", "deploy"}


def test_the_number_of_skills_has_no_limit(mac: Mac, web: Web, plugins: Plugins) -> None:
    """More than the former 50 skills all go to the account."""
    for number in range(30):
        mac.write(f"mine-{number}", "m")
        plugins.write("tools", f"tool-{number}", "t")
    status = _set(mac, "all")
    assert status["skipped"] == []
    assert len(web.skills()) == 60


def test_one_approval_can_cover_more_than_1000_skills() -> None:
    """A first sync of many skills fits in one request."""
    rows = [{"name": f"s{number}", "digest": "d", "side": "mac"} for number in range(1001)]
    assert len(SkillsSyncUpdate.model_validate({"on": True, "approved": rows}).approved) == 1001


def test_one_plugin_on_or_off_changes_no_other_choice(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The switch of one plugin or one skill leaves the state of each other one as it was."""
    mac.write("mine", "m")
    mac.write("other", "o")
    for name in ("alpha", "beta"):
        plugins.write(name, f"{name}-skill", name)
    status = _set(mac, "plugin", "alpha")
    assert set(status["plugins"]) == {"alpha"}
    assert set(web.skills()) == {"alpha-skill"}
    status = _set(mac, "skill", "mine")
    assert set(status["plugins"]) == {"alpha"}
    assert set(web.skills()) == {"alpha-skill", "mine"}
    _set(mac, "plugin", "beta")
    status = _set(mac, "plugin", "alpha", on=False)
    assert set(status["plugins"]) == {"beta"}
    assert status["choice"] == {
        "all": False,
        "skills": {"mine": True},
        "all_plugins": False,
        "plugins": {"alpha": False, "beta": True},
    }
    plugins.write("alpha", "alpha-skill", "new")
    mac.write("mine", "new")
    mac.sync()
    assert web.skills()["alpha-skill"]["SKILL.md"] == _text("alpha")
    assert web.skills()["mine"]["SKILL.md"] == _text("new")


def test_a_failed_skill_does_not_stop_its_plugin(mac: Mac, web: Web, plugins: Plugins) -> None:
    """A plugin with one skill that has no room is partly in the account, and the next plugin still goes."""
    plugins.write("alpha", "large", "l", {"data.bin": b"\0" * 50_000})
    plugins.write("alpha", "small", "s")
    plugins.write("beta", "next", "n")
    web.quota = 10_000
    status = _set(mac, "plugins")
    assert set(web.skills()) == {"small", "next"}
    assert {name: (row["synced"], row["total"]) for name, row in status["plugins"].items()} == {
        "alpha": (1, 2),
        "beta": (1, 1),
    }
    assert status["skipped"] == [{"name": "large", "reason": "full", "plugin": "alpha"}]
    assert status["error"] is None


def test_a_plugin_skill_deleted_in_the_account_stays_deleted(mac: Mac, web: Web, plugins: Plugins) -> None:
    """Only a new switch of the plugin sends it again."""
    plugins.write("tools", "lint", "l")
    _set(mac, "plugin", "tools")
    web.delete("lint")
    status = mac.sync()
    assert [(row["name"], row["reason"]) for row in status["skipped"]] == [("lint", "removed")]
    assert web.skills() == {}
    _set(mac, "plugin", "tools")
    assert set(web.skills()) == {"lint"}


def test_the_route_switches_one_skill_or_plugin(mac: Mac, web: Web, plugins: Plugins) -> None:
    """The settings use the routes of the skills sync for a plugin too, and consent only counts for shown files."""
    server = FastAPI()
    server.include_router(create_local_hosted_link_router(job_store=SimpleNamespace(engine=mac.engine)))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_USER, role="user", groups=()
    )
    client = TestClient(server)
    plugins.write("tools", "lint", "l")
    target = {"kind": "plugin", "name": "tools"}
    [shown] = client.get("/local/skills-sync/preview", params=target).json()["plugins"]
    [row] = shown["send"]
    wrong = {**row, "side": "mac", "digest": "0" * 64}
    client.put("/local/skills-sync", json={"on": True, "target": target, "approved": [wrong]})
    assert web.skills() == {}
    client.put("/local/skills-sync", json={"on": True, "target": target, "approved": [{**row, "side": "mac"}]})
    assert set(web.skills()) == {"lint"}
    # A switch of one without a name changes nothing.
    client.put("/local/skills-sync", json={"on": True, "target": {"kind": "skill"}})
    assert client.get("/local/skills-sync").json()["choice"] == {
        "all": False,
        "skills": {},
        "all_plugins": False,
        "plugins": {"tools": True},
    }
    assert client.put("/local/skills-sync", json={"on": False, "target": target}).json() == _OFF


@on_windows
def test_windows_refuses_a_skill_with_a_junction(tmp_path: Path) -> None:
    """Send no file through a junction, and keep it out of a copy.

    Args:
        tmp_path: The scratch folder.
    """
    outside, skill = tmp_path / "outside", tmp_path / "greet"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: greet\ndescription: Greets.\n---\n")
    make_junction(skill / "door", outside)
    make_junction(tmp_path / "linked", outside)

    for folder in (skill, tmp_path / "linked"):
        local = skills_sync._local_skill(folder)
        assert local is not None
        assert local.refusal == "link"
    assert skills_sync._is_special(skill / "door")


def test_only_a_plugin_server_with_a_plain_address_can_go_to_the_account(mac: Mac, web: Web, plugins: Plugins) -> None:
    """A server that holds or can hold a secret, or that is a command, is not in the answer."""
    plugins.write("tools", "helper", "Help")
    plain = "https://mcp.example.com/v1/mcp"
    entries: dict[str, dict[str, Any]] = {
        "Plain": {"type": "http", "url": plain},
        "short": {"url": "https://mcp.example.com"},
        "header": {"url": plain, "headers": {"Authorization": "x"}},
        "variables": {"url": plain, "env": {}},
        "other": {"url": plain, "oauth": {"clientId": "x"}},
        "stream": {"type": "sse", "url": plain},
        "clear": {"url": "http://mcp.example.com/mcp"},
        "query": {"url": f"{plain}?key=1"},
        "user": {"url": "https://me:pass@mcp.example.com/mcp"},
        "filled": {"url": "https://mcp.example.com/${KEY}"},
        "random": {"url": "https://mcp.example.com/s/a8f3k2l9d0s7q1w5e4r6/mcp"},
        "local": {"url": "https://127.0.0.1/mcp"},
        "command": {"command": "npx", "args": ["server"]},
        "two words": {"url": plain},
    }
    plugins.servers["tools"] = tuple(PluginServer(name, raw) for name, raw in entries.items())
    row = skills_sync.preview(mac.engine, _USER, "plugin", "tools")["plugins"][0]
    assert row["servers"] == [{"name": "plain", "url": plain}, {"name": "short", "url": "https://mcp.example.com"}]


def test_the_values_of_a_plugin_server_stay_on_the_mac(
    mac: Mac, web: Web, plugins: Plugins, caplog: pytest.LogCaptureFixture
) -> None:
    """The arguments, the variables, the headers and a private address are in no preview, state file, status or log."""
    caplog.set_level("DEBUG")
    plugins.write("tools", "helper", "Help")
    plugins.servers["tools"] = (
        PluginServer("command", {"command": "npx", "args": ["--key", "canary-1"], "env": {"KEY": "canary-2"}}),
        PluginServer("header", {"url": "https://mcp.example.com/mcp", "headers": {"Authorization": "canary-3"}}),
        PluginServer("query", {"url": "https://mcp.example.com/mcp?key=canary-4"}),
    )
    shown = skills_sync.preview(mac.engine, _USER, "plugin", "tools")
    status = _set(mac, "plugin", "tools")
    assert set(web.skills()) == {"helper"}
    kept = "".join(file.read_text() for file in mac.state_dir.rglob("*.json"))
    assert kept
    for seen in (json.dumps(shown), json.dumps(status), kept, caplog.text):
        assert "canary" not in seen


@pytest.mark.parametrize("case", ["new", "changed", "changed_on_both", "deleted_on_mac"])
def test_a_skill_whose_hosted_files_are_missing_is_skipped_alone(mac: Mac, web: Web, case: str) -> None:
    """The skill counts as neither deleted nor empty: both sides keep it, and the next skill still syncs."""
    if case != "new":
        web.put("greet", "one")
        mac.on()
        assert "greet" in mac.skills()
    if case != "deleted_on_mac":
        web.put("greet", "two")
    if case == "changed_on_both":
        mac.write("greet", "mine")
    elif case == "deleted_on_mac":
        mac.remove("greet")
    before = mac.skills()
    web.put("next", "hi")
    with Session(web.engine) as session:
        key = session.scalar(select(AccountSkillModel.storage_key).where(AccountSkillModel.name == "greet"))
    store = account_files.account_store()
    archive = store.get(cast(str, key))
    store.delete(cast(str, key))
    status = mac.on()
    if status["waiting"]:
        status = mac.approve_all(status)
    assert (status["error"], status["skipped"]) == (None, [{"name": "greet", "reason": "refused"}])
    assert {name: files for name, files in mac.skills().items() if name != "next"} == before
    assert "next" in mac.skills()
    assert not [call for call in web.calls if call[0] in {"PUT", "DELETE"}]
    store.put(cast(str, key), archive)
    assert "greet" in web.skills()
    assert mac.sync()["skipped"] == []
