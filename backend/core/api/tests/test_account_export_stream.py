"""The account export with skills: it is made and sent in parts, one skill at a time (SKY-1753)."""

from __future__ import annotations

import base64
import csv
import io
import json
import pickle
import random
import tracemalloc
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from xml.etree import ElementTree as ET

import pyarrow.feather as feather
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, delete, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from ...service_gateway.agents.web_skills import read_upload, store_skill
from ...storage.account_files import EXPORT_PREFIX, account_store
from ...storage.models import AccountSkillModel, Base, UserModel
from .. import account_data_service, account_export_formats
from ..account_data_service import export_account
from ..account_export_formats import EXPORT_FORMATS, render_export
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.account_data import create_account_data_router
from .export_rig import download_export, wait_for_builds

_OWNER = "owner@example.com"
_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_TEXT = 'Say שלום.\n"quoted", back\\slash\u2028<&>\x01'
_BINARY = b"\xff\x00"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Make a store with a real connection pool.

    Args:
        tmp_path: The folder of the database file.

    Yields:
        The engine.
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'store.db'}", poolclass=QueuePool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add(UserModel(email=_OWNER, name="Owner", password_hash="x"))
    yield engine
    engine.dispose()


def _add(engine: Engine, *names: str, extra: dict[str, bytes] | None = None) -> None:
    """Store skills with a text file and a binary file.

    Args:
        engine: The store.
        *names: The skills.
        extra: More files of each skill.
    """
    for name in names:
        files = {"SKILL.md": _TEXT.encode(), "logo.bin": _BINARY, **(extra or {})}
        store_skill(engine, _OWNER, read_upload([(f"{name}/{p}", data) for p, data in files.items()]), written_by="web")


def _parts(engine: Engine, export_format: str) -> Iterator[bytes]:
    """Start an export.

    Args:
        engine: The store.
        export_format: The format.

    Returns:
        The parts of the file.
    """
    with Session(engine) as session:
        bundle = export_account(session, _OWNER)
    return render_export(bundle, cast(Any, export_format), "2026-01-01").content


def _client(engine: Engine) -> TestClient:
    """Serve the export route for the owner.

    Args:
        engine: The store.

    Returns:
        The client.
    """
    app = FastAPI()
    store = type("Store", (), {"engine": engine})()
    app.include_router(create_account_data_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_OWNER, role="user", groups=()
    )
    return TestClient(app)


def _skills(names: tuple[str, ...]) -> list[dict[str, Any]]:
    """List what the export says about the skills of :func:`_add`, without their description and times.

    Args:
        names: The skills.

    Returns:
        The rows.
    """
    files = [{"path": "SKILL.md", "text": _TEXT}, {"path": "logo.bin", "base64": base64.b64encode(_BINARY).decode()}]
    return [{"name": name, "enabled": True, "files": files} for name in names]


def _table(content: bytes, name: str, export_format: str) -> list[dict[str, Any]] | None:
    """Read one table of a tabular export.

    Args:
        content: The ZIP.
        name: The table.
        export_format: The format of its files.

    Returns:
        Its rows, or ``None`` when the ZIP does not have it.
    """
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        member = f"skynet-account-export/{name}.{export_format}"
        if member not in archive.namelist():
            return None
        data = archive.read(member)
    if export_format == "csv":
        return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    read = pq.read_table if export_format == "parquet" else feather.read_table
    return read(io.BytesIO(data)).to_pylist()


@pytest.mark.parametrize("names", [(), ("a",), ("a", "b", "c")])
def test_the_whole_document_formats_keep_their_form(engine: Engine, names: tuple[str, ...]) -> None:
    """JSON has the bytes of one ``json.dumps``, and Pickle has the same document."""
    _add(engine, *names)
    response = download_export(_client(engine))
    body = json.loads(response.content)
    assert response.content == json.dumps(body, ensure_ascii=False, indent=2).encode()
    assert [{k: v for k, v in row.items() if k in {"name", "enabled", "files"}} for row in body["skills"]] == _skills(
        names
    )
    assert list(body)[-4:] == ["skills", "skill_deletions", "ai_consent", "content_reports"]
    if names:
        assert list(body["skills"][0]) == ["name", "description", "enabled", "files", "created_at", "updated_at"]
    pickled = pickle.loads(download_export(_client(engine), "pkl").content)
    assert list(pickled) == list(body)
    assert {**pickled, "exported_at": None} == {**body, "exported_at": None}


@pytest.mark.parametrize("names", [(), ("a",), ("a", "b", "c")])
@pytest.mark.parametrize("export_format", ["csv", "parquet", "feather"])
def test_the_tables_keep_their_form(engine: Engine, names: tuple[str, ...], export_format: str) -> None:
    """Each file is one row that names its skill, and an account without skills has no table of files."""
    _add(engine, *names)
    content = b"".join(_parts(engine, export_format))
    rows = _table(content, "skills", export_format)
    assert rows is not None
    assert [row["name"] for row in rows] == list(names)
    assert all("files" not in row for row in rows)
    empty, number = ("", str) if export_format == "csv" else (None, int)
    expected = [
        row
        for index in range(len(names))
        for row in (
            {"parent_id": number(index), "path": "SKILL.md", "text": _TEXT, "base64": empty},
            {"parent_id": number(index), "path": "logo.bin", "text": empty, "base64": "/wA="},
        )
    ]
    assert _table(content, "skills_files", export_format) == (expected or None)


@pytest.mark.parametrize("export_format", ["json", "csv", "pkl"])
def test_the_memory_does_not_grow_with_the_number_of_skills(engine: Engine, export_format: str) -> None:
    """Four times the skills need the same memory. Two skills are in memory while the next one is read."""
    # Random data, so that the stored archives are as large as the files.
    extra = {"data.bin": random.Random(1).randbytes(1024 * 1024)}

    def peak() -> int:
        """Measure one export.

        Returns:
            The most bytes that were in use at one time.
        """
        tracemalloc.start()
        try:
            size = sum(len(part) for part in _parts(engine, export_format))
            assert size > 0
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    _add(engine, *"ab", extra=extra)
    peak()
    two = peak()
    _add(engine, *"cdefgh", extra=extra)
    assert peak() < two * 1.2


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_the_parts_are_small_and_hold_no_connection(engine: Engine, export_format: str) -> None:
    """A slow client keeps no connection of the pool, and no part stops the event loop for long."""
    _add(engine, "a", "b", extra={"data.bin": random.Random(1).randbytes(300_000)})
    pool = cast(QueuePool, engine.pool)
    used = []
    event.listen(engine, "checkout", lambda *_: used.append(1))
    parts = _parts(engine, export_format)
    before = len(used)
    for part in parts:
        assert 0 < len(part) <= 64 * 1024
        assert pool.checkedout() == 0
    assert len(used) == before + 2


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_an_error_in_the_middle_breaks_the_download(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, export_format: str
) -> None:
    """The response never says that it is complete, and what arrived is not a valid file."""
    _add(engine, "a", "b", "c", extra={"data.bin": random.Random(1).randbytes(300_000)})
    read = account_data_service.exported_files
    calls = []

    def fail_once(archive: bytes) -> list[dict[str, str]]:
        """Fail for the second skill.

        Args:
            archive: The skill.

        Returns:
            Its files.

        Raises:
            OSError: For the second skill.
        """
        calls.append(1)
        if len(calls) == 2:
            raise OSError("the database is gone")
        return read(archive)

    monkeypatch.setattr(account_data_service, "exported_files", fail_once)
    got = bytearray()
    parts = _parts(engine, export_format)
    with pytest.raises(OSError, match="gone"):
        for part in parts:
            got += part
    assert got
    assert next(parts, None) is None
    with pytest.raises((ValueError, zipfile.BadZipFile, pickle.UnpicklingError, EOFError)):
        if export_format == "json":
            json.loads(got)
        elif export_format == "pkl":
            pickle.loads(got)
        else:
            zipfile.ZipFile(io.BytesIO(got))

    calls.clear()
    client = _client(engine)
    assert client.post("/account/export/start", params={"format": export_format}).status_code == 202
    wait_for_builds()
    assert client.get("/account/export/status").json()["state"] == "failed"
    assert account_store().list(EXPORT_PREFIX) == []


def _files_sheet(content: bytes) -> tuple[bytes, list[list[str]]]:
    """Read the sheet of the skill files.

    Args:
        content: The workbook.

    Returns:
        Its XML and the text of the cells of each row.
    """
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        # ZIP64 needs version 45, and Excel can show a repair warning for it.
        assert {info.extract_version for info in archive.infolist()} == {20}
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        names = [sheet.attrib["name"] for sheet in workbook.iter(f"{_SHEET}sheet")]
        xml = archive.read(f"xl/worksheets/sheet{names.index('skills_files') + 1}.xml")
    rows = ET.fromstring(xml).iter(f"{_SHEET}row")
    return xml, [["".join(cell.itertext()) for cell in row] for row in rows]


def test_a_small_workbook_has_all_rows_and_no_zip64(engine: Engine) -> None:
    """A table that fits has no cut."""
    _add(engine, "a", "b")
    xml, rows = _files_sheet(b"".join(_parts(engine, "xlsx")))
    assert [row[:2] for row in rows] == [
        ["parent_id", "path"],
        ["0", "SKILL.md"],
        ["0", "logo.bin"],
        ["1", "SKILL.md"],
        ["1", "logo.bin"],
    ]
    assert b"truncated" not in xml


def test_a_sheet_with_too_many_rows_ends_with_a_note(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The workbook stays valid, and the note is the last row that Excel opens."""
    _add(engine, *"abcd")
    _, all_rows = _files_sheet(b"".join(_parts(engine, "xlsx")))
    monkeypatch.setattr(account_export_formats, "_XLSX_ROW_LIMIT", 6)
    _, rows = _files_sheet(b"".join(_parts(engine, "xlsx")))
    assert rows == [*all_rows[:5], ["…[truncated, see the JSON export]"]]


def test_a_sheet_with_too_many_bytes_ends_with_a_note(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The workbook stays valid, and the note is inside the size limit wherever the limit cuts a row."""
    _add(engine, *"abcdefgh")
    whole, all_rows = _files_sheet(b"".join(_parts(engine, "xlsx")))
    for limit in range(len(whole) // 2, len(whole) // 2 + 400, 25):
        monkeypatch.setattr(account_export_formats, "_XLSX_SHEET_BYTES", limit)
        xml, rows = _files_sheet(b"".join(_parts(engine, "xlsx")))
        assert len(xml) <= limit
        assert 2 < len(rows) < len(all_rows)
        assert rows == [*all_rows[: len(rows) - 1], ["…[truncated, see the JSON export]"]]


def test_an_error_before_the_first_part_fails_the_export(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner sees the failure, and gets no broken file."""

    def fail(_session: Session, _username: str) -> None:
        """Fail as a lost database does."""
        raise OSError("the database is gone")

    monkeypatch.setattr("core.api.account_export_job.export_account", fail)
    client = _client(engine)
    client.post("/account/export/start")
    wait_for_builds()
    assert client.get("/account/export/status").json() == {"state": "failed", "format": "json", "expires_at": None}


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_a_skill_that_the_user_deletes_during_the_export_has_no_files(engine: Engine, export_format: str) -> None:
    """The list of skills is from the start, and the file stays valid."""
    _add(engine, "a", "b")
    parts = _parts(engine, export_format)
    with Session(engine) as session:
        session.execute(delete(AccountSkillModel))
        session.commit()
    content = b"".join(parts)
    if export_format in {"json", "pkl"}:
        skills = (json if export_format == "json" else pickle).loads(content)["skills"]
        assert [(row["name"], row["files"]) for row in skills] == [("a", []), ("b", [])]
    elif export_format == "xlsx":
        assert zipfile.ZipFile(io.BytesIO(content)).testzip() is None
    else:
        assert _table(content, "skills_files", export_format) == []


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_a_skill_whose_stored_files_are_missing_stays_with_a_note(
    engine: Engine, export_format: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The export has each skill, the files of the other one, and a clear note in place of the missing files."""
    _add(engine, "a", "b")
    with Session(engine) as session:
        key = session.scalar(select(AccountSkillModel.storage_key).where(AccountSkillModel.name == "a"))
    assert key is not None
    account_store().delete(key)
    content = b"".join(_parts(engine, export_format))
    note = "…[missing, the stored files of this skill were not found]"
    if export_format in {"json", "pkl"}:
        skills = (json if export_format == "json" else pickle).loads(content)["skills"]
        assert [(row["name"], [file["path"] for file in row["files"]]) for row in skills] == [
            ("a", [note]),
            ("b", ["SKILL.md", "logo.bin"]),
        ]
        assert skills[0]["files"] == [{"path": note}]
    elif export_format == "xlsx":
        _, rows = _files_sheet(content)
        assert rows[1] == ["0", note, "0"]
        assert [row[1] for row in rows[2:]] == ["SKILL.md", "logo.bin"]
    else:
        rows = _table(content, "skills_files", export_format)
        assert rows is not None
        assert [row["path"] for row in rows] == [note, "SKILL.md", "logo.bin"]
        assert (rows[0]["text"] or None, rows[0]["base64"] or None) == (None, None)
    assert "missing" in caplog.text


def test_a_store_that_does_not_answer_fails_the_export(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a missing object gets a note. The user can try again after every other error."""
    _add(engine, "a")

    def fail(*_args: Any) -> bytes:
        """Fail as a lost store does."""
        raise OSError("the store is gone")

    monkeypatch.setattr(type(account_store()), "get", fail)
    with pytest.raises(OSError, match="gone"):
        b"".join(_parts(engine, "json"))
