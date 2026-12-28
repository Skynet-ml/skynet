"""The account export that is built in the background and downloaded through a link (SKY-1756)."""

from __future__ import annotations

import base64
import io
import json
import logging
import random
import re
import socket
import threading
import time
import tracemalloc
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, delete, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from ...config import app_env
from ...service_gateway.agents.web_skills import read_upload, store_skill
from ...storage.account_files import EXPORT_PREFIX, account_store
from ...storage.models import AccountExportModel, Base, UserModel
from .. import account_export_job, observability
from ..account_export_formats import EXPORT_FORMATS
from ..account_export_job import start_export, stop_exports, sweep_exports
from ..app import SSEFriendlyGZipMiddleware
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.account_data import create_account_data_router
from .export_rig import download_export, wait_for_builds

_OWNER = "owner@example.test"
_OTHER = "other@example.test"
_START = "/account/export/start"
_STATUS = "/account/export/status"
_LINK = "/account/export/link"
_POSTGRES = app_env("APP_BUDGET_TEST_DB_URL") or ""


def _seed(engine: Engine) -> None:
    """Make the tables and two accounts.

    Args:
        engine: The database.
    """
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add_all(UserModel(email=email, name="N", password_hash="x") for email in (_OWNER, _OTHER))


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Make a database with a real connection pool and two accounts.

    Args:
        tmp_path: The folder of the database file.

    Yields:
        The engine.
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'store.db'}", poolclass=QueuePool, connect_args={"check_same_thread": False}
    )
    _seed(engine)
    yield engine
    stop_exports()
    wait_for_builds()
    engine.dispose()


@pytest.fixture
def client(engine: Engine) -> TestClient:
    """Serve the routes behind the app's own compression. The ``X-User`` header is the sign-in.

    Args:
        engine: The database.

    Returns:
        The client, which is signed in as the owner.
    """
    app = FastAPI()
    app.add_middleware(SSEFriendlyGZipMiddleware, minimum_size=1024, compresslevel=6)
    app.include_router(create_account_data_router(job_store=SimpleNamespace(engine=engine)))

    def user(request: Request) -> AuthenticatedUser:
        """Read the caller.

        Args:
            request: The request.

        Returns:
            The user of the header.
        """
        return AuthenticatedUser(username=request.headers["X-User"], role="user", groups=())

    app.dependency_overrides[get_authenticated_user] = user
    return TestClient(app, headers={"X-User": _OWNER})


class _Gate:
    """Holds each build before it reads the account."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Close the gate.

        Args:
            monkeypatch: Pytest's patch fixture.
        """
        self.open = threading.Event()
        self.arrived = threading.Semaphore(0)
        self.builds = 0
        self._real = account_export_job.export_account
        monkeypatch.setattr(account_export_job, "export_account", self._export)

    def _export(self, session: Session, username: str) -> dict[str, Any]:
        """Wait, then read the account.

        Args:
            session: The database session.
            username: The account.

        Returns:
            The export.
        """
        self.builds += 1
        session.close()
        self.arrived.release()
        assert self.open.wait(30)
        return self._real(session, username)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> Iterator[_Gate]:
    """Hold the builds of a test, and let them go before the database closes.

    Args:
        monkeypatch: Pytest's patch fixture.
        engine: The database, which must close after the gate opens.

    Yields:
        The gate.
    """
    gate = _Gate(monkeypatch)
    yield gate
    gate.open.set()
    wait_for_builds()


def _row(engine: Engine, username: str = _OWNER) -> AccountExportModel | None:
    """Read the export of an account.

    Args:
        engine: The database.
        username: The account.

    Returns:
        The row.
    """
    with Session(engine) as session:
        return session.get(AccountExportModel, username)


def _set(engine: Engine, **values: Any) -> None:
    """Change the owner's export.

    Args:
        engine: The database.
        **values: The new values.
    """
    with Session(engine) as session, session.begin():
        session.execute(update(AccountExportModel).where(AccountExportModel.username == _OWNER).values(**values))


def _objects() -> list[str]:
    """List the saved exports.

    Returns:
        The keys.
    """
    return account_store().list(EXPORT_PREFIX)


def _ago(**time_ago: float) -> datetime:
    """Give a time in the past.

    Args:
        **time_ago: The arguments of ``timedelta``.

    Returns:
        The time.
    """
    return datetime.now(UTC) - timedelta(**time_ago)


def test_a_second_start_joins_the_build_that_runs(client: TestClient, gate: _Gate) -> None:
    """Many starts at the same time build one file, and each caller sees that build."""
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: client.post(_START), range(8)))
    assert {(answer.status_code, answer.json()["state"]) for answer in answers} == {(202, "building")}
    assert client.post(_START, params={"format": "csv"}).json()["format"] == "json"
    assert client.get(_STATUS).json() == {"state": "building", "format": "json", "expires_at": None}
    gate.open.set()
    wait_for_builds()
    assert gate.builds == 1
    assert client.get(_STATUS).json()["state"] == "ready"
    assert len(_objects()) == 1


@pytest.mark.skipif(not _POSTGRES.startswith("postgresql"), reason="Set APP_BUDGET_TEST_DB_URL to a disposable one.")
def test_two_starts_on_postgresql_build_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first start of an account, a start after a failure and the finish are safe with real locks."""
    schema = f"sky1756_job_{uuid4().hex}"
    admin = create_engine(_POSTGRES)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_POSTGRES, pool_size=10, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        _seed(engine)
        for _ in range(2):
            with monkeypatch.context() as patch:
                gate = _Gate(patch)
                with ThreadPoolExecutor(8) as pool:
                    states = list(pool.map(lambda _: start_export(engine, _OWNER, "json").state, range(8)))
                gate.open.set()
                wait_for_builds()
            assert (set(states), gate.builds) == ({"building"}, 1)
            row = _row(engine)
            assert row is not None
            assert row.state == "ready"
            assert _objects() == [row.storage_key]
            _set(engine, state="failed")
    finally:
        engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_only_the_owner_gets_the_link(client: TestClient, engine: Engine) -> None:
    """Another user, a caller without a sign-in and a wrong token get nothing."""
    content = download_export(client).content
    assert json.loads(content)["account"]["email"] == _OWNER

    other = {"X-User": _OTHER}
    assert client.get(_STATUS, headers=other).json()["state"] == "none"
    assert client.post(_LINK, headers=other).status_code == 409
    assert client.get("/account/export/file", params={"token": "wrong"}).status_code == 404
    cast(FastAPI, client.app).dependency_overrides.clear()
    for method, path in (("POST", _START), ("GET", _STATUS), ("POST", _LINK)):
        assert client.request(method, path).status_code in {401, 403}
    row = _row(engine)
    assert row is not None
    assert _OWNER not in str(row.storage_key)


def test_a_link_ends_and_a_new_one_works(client: TestClient, engine: Engine) -> None:
    """A link lives one hour. The database holds only its hash, and the page can ask for the next link."""
    first = download_export(client)
    url = client.post(_LINK).json()["url"]
    row = _row(engine)
    assert row is not None
    assert row.link_expires_at is not None
    assert url.partition("token=")[2] != row.link_hash
    left = row.link_expires_at.replace(tzinfo=UTC) - datetime.now(UTC)
    assert timedelta(minutes=59) < left <= timedelta(hours=1)
    _set(engine, link_expires_at=_ago(seconds=1))
    assert client.get(url).status_code == 404
    assert client.get(client.post(_LINK).json()["url"]).content == first.content


def test_a_saved_export_ends(client: TestClient, engine: Engine) -> None:
    """After 24 hours the link stops, the page offers a new export, and the sweep deletes the row and the file."""
    download_export(client)
    url = client.post(_LINK).json()["url"]
    ends = datetime.fromisoformat(client.get(_STATUS).json()["expires_at"])
    assert timedelta(hours=23, minutes=59) < ends - datetime.now(UTC) <= timedelta(hours=24)
    sweep_exports(engine)
    assert len(_objects()) == 1

    _set(engine, expires_at=_ago(seconds=1))
    assert client.get(_STATUS).json()["state"] == "none"
    assert client.post(_LINK).status_code == 409
    sweep_exports(engine)
    assert _row(engine) is None
    assert _objects() == []
    assert client.get(url).status_code == 404


def test_a_new_export_replaces_the_old_file(client: TestClient) -> None:
    """An account has one saved file at most."""
    download_export(client)
    (first,) = _objects()
    download_export(client, "csv")
    (second,) = _objects()
    assert first != second


def test_a_download_continues_from_a_given_byte(client: TestClient) -> None:
    """The rest of the file has its true bytes also for a browser that accepts compressed answers."""
    whole = download_export(client)
    url = client.post(_LINK).json()["url"]
    accepts = {"Accept-Encoding": "gzip"}
    assert whole.headers["accept-ranges"] == "bytes"
    assert int(whole.headers["content-length"]) == len(whole.content) > 1024
    assert "attachment" in whole.headers["content-disposition"]

    cut = len(whole.content) // 2
    rest = client.get(url, headers={**accepts, "Range": f"bytes={cut}-", "If-Range": whole.headers["etag"]})
    assert rest.status_code == 206
    assert rest.headers["content-range"] == f"bytes {cut}-{len(whole.content) - 1}/{len(whole.content)}"
    assert whole.content[:cut] + rest.content == whole.content
    assert client.get(url, headers={**accepts, "Range": f"bytes={len(whole.content)}-"}).status_code == 416


def test_a_real_server_logs_a_download_without_its_token(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Uvicorn writes a line for the download and for its rest, and no line holds the token."""
    whole = download_export(client)
    url = client.post(_LINK).json()["url"]
    token = url.partition("token=")[2]
    assert token
    lines: list[str] = []

    class Printed(logging.Handler):
        """Keeps each line."""

        def emit(self, record: logging.LogRecord) -> None:
            """Keep the line.

            Args:
                record: The record.
            """
            lines.append(record.getMessage())

    access, root = logging.getLogger("uvicorn.access"), logging.getLogger()
    monkeypatch.setattr(access, "filters", [])
    monkeypatch.setattr(access, "handlers", [Printed()])
    monkeypatch.setattr(access, "level", logging.INFO)
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    level = root.level
    observability.configure_logging()
    root.setLevel(level)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(client.app, log_config=None, lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 10
            while not server.started:
                assert time.monotonic() < end, "the server did not start"
                time.sleep(0.01)
            with httpx.Client(base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", trust_env=False) as browser:
                first = browser.get(url)
                rest = browser.get(url, headers={"Range": "bytes=100-"})
        finally:
            server.should_exit = True
            thread.join(10)

    assert (first.status_code, first.content) == (200, whole.content)
    assert (rest.status_code, rest.content) == (206, whole.content[100:])
    assert [line.partition(" - ")[2] for line in lines] == [
        '"GET /account/export/file HTTP/1.1" 200',
        '"GET /account/export/file HTTP/1.1" 206',
    ]
    assert token not in "".join(lines)


def test_a_bucket_signs_its_own_link(client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The link of a bucket ends with the file, and this server sends no file of a bucket."""
    download_export(client)
    signed: list[tuple[Any, ...]] = []

    class Bucket:
        """A bucket that only signs."""

        def link(self, key: str, seconds: int, *, filename: str, media_type: str) -> str:
            """Sign a link.

            Args:
                key: The object.
                seconds: The life of the link.
                filename: The name of the file.
                media_type: Its type.

            Returns:
                The link.
            """
            signed.append((key, seconds, filename, media_type))
            return "https://bucket.example.test/signed"

    monkeypatch.setattr(account_export_job, "account_store", Bucket)
    row = _row(engine)
    assert row is not None
    assert client.post(_LINK).json() == {"url": "https://bucket.example.test/signed"}
    assert signed.pop() in [(row.storage_key, seconds, row.filename, "application/json") for seconds in (3599, 3600)]
    _set(engine, expires_at=datetime.now(UTC) + timedelta(seconds=60))
    client.post(_LINK)
    assert signed[0][1] <= 60


def test_a_failed_export_can_start_again(client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A store that fails gives a failed state without a file, and the next start gives the file."""
    store = account_store()

    def fail(*_args: Any) -> None:
        """Fail."""
        raise OSError("no space")

    with monkeypatch.context() as patch:
        patch.setattr(type(store), "put_stream", fail)
        assert client.post(_START).json()["state"] == "building"
        wait_for_builds()
    assert client.get(_STATUS).json()["state"] == "failed"
    assert client.post(_LINK).status_code == 409
    assert download_export(client).status_code == 200


@pytest.mark.parametrize("reader", ["status", "start", "sweep"])
def test_a_build_whose_server_crashed_fails_and_starts_again(client: TestClient, engine: Engine, reader: str) -> None:
    """A row that says "building" without a beat is lost, and never blocks the account."""
    download_export(client)
    _set(engine, state="building", beat_at=_ago(seconds=60))
    assert client.get(_STATUS).json()["state"] == "building"
    _set(engine, beat_at=_ago(seconds=91))
    if reader == "status":
        assert client.get(_STATUS).json()["state"] == "failed"
    elif reader == "sweep":
        sweep_exports(engine)
        row = _row(engine)
        assert row is not None
        assert (row.state, row.storage_key, _objects()) == ("failed", None, [])
    assert download_export(client).status_code == 200
    assert len(_objects()) == 1


def test_a_deploy_fails_the_build_at_once(client: TestClient, gate: _Gate) -> None:
    """The stopped server marks its build, and its late thread changes nothing in the next build."""
    client.post(_START)
    assert gate.arrived.acquire(timeout=30)
    stop_exports()
    assert client.get(_STATUS).json()["state"] == "failed"
    client.post(_START, params={"format": "csv"})
    assert gate.arrived.acquire(timeout=30)
    gate.open.set()
    wait_for_builds()
    status = client.get(_STATUS).json()
    assert (status["state"], status["format"]) == ("ready", "csv")
    assert len(_objects()) == 1


def test_a_build_keeps_its_beat(
    client: TestClient, engine: Engine, gate: _Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long build never looks lost, also while it waits for its turn."""
    monkeypatch.setattr(account_export_job, "BEAT_SECONDS", 0.02)
    monkeypatch.setattr(account_export_job, "_slots", threading.Semaphore(0))
    client.post(_START)
    old = _ago(seconds=80)
    _set(engine, beat_at=old)
    end = time.monotonic() + 30
    while (row := _row(engine)) is None or row.beat_at.replace(tzinfo=UTC) <= old + timedelta(seconds=60):
        assert time.monotonic() < end
        time.sleep(0.01)
    assert gate.builds == 0
    account_export_job._slots.release()
    gate.open.set()
    wait_for_builds()
    assert client.get(_STATUS).json()["state"] == "ready"


def test_a_deleted_account_keeps_no_export(client: TestClient, engine: Engine, gate: _Gate) -> None:
    """A build that runs while the account goes away leaves no file, and no new build starts."""
    client.post(_START)
    assert gate.arrived.acquire(timeout=30)
    with Session(engine) as session, session.begin():
        session.execute(delete(AccountExportModel))
        session.execute(delete(UserModel).where(UserModel.email == _OWNER))
    gate.open.set()
    wait_for_builds()
    assert _objects() == []
    assert client.post(_START).status_code == 401
    with Session(engine) as session:
        assert session.scalars(select(AccountExportModel)).all() == []


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_the_memory_of_a_build_does_not_grow_with_the_skills(
    client: TestClient, engine: Engine, export_format: str
) -> None:
    """Four times the skills need the same memory, from the read of the store to the write of the file."""

    def add(names: str) -> None:
        """Store skills of one megabyte.

        Args:
            names: One letter for each skill.
        """
        for name in names:
            # Random data, so that the stored archives and the export are as large as the files.
            files = [(f"{name}/SKILL.md", b"Hi."), (f"{name}/data.bin", random.Random(name).randbytes(1024 * 1024))]
            store_skill(engine, _OWNER, read_upload(files), written_by="web")

    def peak() -> int:
        """Build one export.

        Returns:
            The most bytes that were in use at one time.
        """
        tracemalloc.start()
        try:
            client.post(_START, params={"format": export_format})
            wait_for_builds()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    add("ab")
    peak()
    two = peak()
    add("cdefgh")
    assert peak() < two * 1.3
    assert client.get(_STATUS).json()["state"] == "ready"
    row = _row(engine)
    assert row is not None
    assert row.byte_size == len(account_store().get(str(row.storage_key))) > 8 * 1024 * 1024


def test_the_workbook_holds_every_byte_of_a_large_file(client: TestClient, engine: Engine) -> None:
    """Excel cuts a cell at 32,767 characters, so a file takes more rows, and no byte is lost."""
    files = {
        "SKILL.md": "Say שלום 🎉 <&>\n" * 9000,
        "control.txt": "a\r\nb\x01",
        "empty.txt": "",
        # Some readers take these for the escape of one character.
        "escape.txt": "_x0041_ and _X000d_",
        "logo.bin": random.Random(1).randbytes(100_000),
    }
    upload = [(f"big/{path}", data.encode() if isinstance(data, str) else data) for path, data in files.items()]
    store_skill(engine, _OWNER, read_upload(upload), written_by="web")
    content = download_export(client, "xlsx").content

    space = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(content)) as book:
        sheets = ET.fromstring(book.read("xl/workbook.xml")).iter(f"{space}sheet")
        number = [sheet.get("name") for sheet in sheets].index("skills_files") + 1
        sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{number}.xml"))
    rows = [
        {re.sub(r"\d", "", cell.get("r", "")): "".join(cell.itertext()) for cell in row}
        for row in sheet.iter(f"{space}row")
    ]
    names = rows[0]
    got: dict[str, bytes] = {}
    for row in ({names[column]: value for column, value in cells.items()} for cells in rows[1:]):
        assert all(len(value.encode("utf-16-le")) // 2 <= 32767 for value in row.values())
        assert not any(re.search("_x[0-9a-f]{4}_", value, re.IGNORECASE) for value in row.values())
        value = row.get("text", "").encode() or row.get("base64", "").encode()
        got[row["path"]] = got.get(row["path"], b"") + value
    want = {path.partition("/")[2]: data for path, data in upload}
    assert got.keys() == want.keys()
    for path, data in want.items():
        assert got[path] == data or base64.b64decode(got[path]) == data


@pytest.mark.parametrize("reader", ["status", "start", "sweep"])
def test_a_live_build_with_an_old_beat_is_not_lost(
    client: TestClient, engine: Engine, gate: _Gate, reader: str
) -> None:
    """After a sleep of the Mac the beat is old, but the build still runs in this process."""
    client.post(_START)
    assert gate.arrived.acquire(timeout=30)
    _set(engine, beat_at=_ago(seconds=600))
    if reader == "start":
        assert client.post(_START, params={"format": "csv"}).json()["format"] == "json"
    elif reader == "sweep":
        sweep_exports(engine)
    assert client.get(_STATUS).json()["state"] == "building"
    gate.open.set()
    wait_for_builds()
    assert client.get(_STATUS).json()["state"] == "ready"
    assert gate.builds == 1


@pytest.mark.parametrize("thread", ["account-export-beat", "account-export"])
def test_a_build_whose_thread_cannot_start_does_not_block_the_account(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch, thread: str
) -> None:
    """No beat goes on, so the row becomes lost and the user can start again."""
    monkeypatch.setattr(account_export_job, "BEAT_SECONDS", 0.02)
    start = threading.Thread.start

    def fail(self: threading.Thread) -> None:
        """Fail for one thread of the build.

        Raises:
            RuntimeError: For that thread.
        """
        if self.name == thread:
            raise RuntimeError("can't start new thread")
        start(self)

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail)
        with pytest.raises(RuntimeError, match="new thread"):
            start_export(engine, _OWNER, "json")
    end = time.monotonic() + 30
    while any(running.name == "account-export-beat" for running in threading.enumerate()):
        assert time.monotonic() < end
        time.sleep(0.01)
    _set(engine, beat_at=_ago(seconds=91))
    assert client.get(_STATUS).json()["state"] == "failed"
    assert download_export(client).status_code == 200


def test_a_build_that_ends_during_a_status_read_is_ready(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another server finishes the build after the read and before the update."""
    download_export(client)
    _set(engine, state="building", beat_at=_ago(seconds=91))
    fail_building = account_export_job._fail_building

    def finish_first(*args: Any) -> None:
        """Finish the build, then try to fail it.

        Args:
            *args: The attempt.
        """
        _set(engine, state="ready")
        fail_building(*args)

    monkeypatch.setattr(account_export_job, "_fail_building", finish_first)
    assert client.get(_STATUS).json()["state"] == "ready"
    assert client.post(_LINK).status_code == 200
