"""The skill archives in the object store: write, move, read, delete and sweep (SKY-1756)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from core.api.errors import DomainError
from core.config import settings
from core.service_gateway.agents.web_skills import (
    UploadedSkill,
    delete_skill,
    exported_files,
    read_upload,
    replace_skill,
    store_skill,
)
from core.storage import account_files
from core.storage.account_files import (
    EXPORT_PREFIX,
    SKILL_PREFIX,
    account_store,
    move_skill_archives,
    new_key,
    read_skill_archive,
    sweep_orphans,
)
from core.storage.models import AccountSkillModel, Base
from core.storage.object_store import LocalObjectStore, S3ObjectStore
from core.storage.usage import compute_user_storage

_OWNER = "owner@example.test"


class _ServerStoppedError(BaseException):
    """The process ends here. No ``except Exception`` sees it."""


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Make a database with a real connection pool.

    Args:
        tmp_path: The folder of the database file.

    Yields:
        The engine.
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'store.db'}", poolclass=QueuePool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalObjectStore:
    """Give one store object, so a test can break its methods.

    Args:
        monkeypatch: Pytest's patch fixture.
        tmp_path: The folder of the objects.

    Returns:
        The store.
    """
    store = LocalObjectStore(tmp_path / "objects")
    monkeypatch.setattr(account_files, "account_store", lambda: store)
    return store


def _skill(name: str, body: str) -> UploadedSkill:
    """Read the upload of a skill.

    Args:
        name: Its name.
        body: Its instructions.

    Returns:
        The skill.
    """
    return read_upload([(f"{name}/SKILL.md", body.encode())])


def _add(engine: Engine, name: str, body: str) -> str:
    """Store a skill as the upload does.

    Args:
        engine: The database.
        name: Its name.
        body: Its instructions.

    Returns:
        Its id.
    """
    return store_skill(engine, _OWNER, _skill(name, body), written_by="web")


def _write_as_old_release(engine: Engine, skill_id: str, skill: UploadedSkill) -> None:
    """Put the archive in the row, as a server of the release before this one does. It knows no key.

    Args:
        engine: The database.
        skill_id: The skill.
        skill: Its files.
    """
    with Session(engine) as session, session.begin():
        session.execute(
            update(AccountSkillModel)
            .where(AccountSkillModel.id == skill_id)
            .values(archive=skill.archive, digest=skill.digest, byte_size=skill.byte_size)
        )


def _old_skills(engine: Engine, store: LocalObjectStore) -> dict[str, str]:
    """Add three skills whose archives are only in the database.

    Args:
        engine: The database.
        store: The store, which is empty afterwards.

    Returns:
        The text of each skill by its id.
    """
    skills = {}
    for name in "abc":
        skill_id = _add(engine, name, f"Text {name}")
        _write_as_old_release(engine, skill_id, _skill(name, f"Text {name}"))
        skills[skill_id] = f"Text {name}"
    with Session(engine) as session, session.begin():
        session.execute(update(AccountSkillModel).values(storage_key=None))
    for key in store.list(""):
        store.delete(key)
    return skills


def _texts(engine: Engine) -> dict[str, str]:
    """Read every skill as the API does.

    Args:
        engine: The database.

    Returns:
        The text of each skill by its id.
    """
    with Session(engine) as session:
        ids = session.scalars(select(AccountSkillModel.id)).all()
    texts = {}
    for skill_id in ids:
        stored = read_skill_archive(engine, AccountSkillModel.id == skill_id)
        assert stored is not None
        texts[skill_id] = exported_files(stored[1])[0]["text"]
    return texts


def _rows(engine: Engine) -> list[tuple[bytes | None, str | None]]:
    """Read where each row says its archive is.

    Args:
        engine: The database.

    Returns:
        The archive and the key of each row.
    """
    with Session(engine) as session:
        return [
            (row.archive, row.storage_key)
            for row in session.execute(select(AccountSkillModel.archive, AccountSkillModel.storage_key))
        ]


def _break(monkeypatch: pytest.MonkeyPatch, store: LocalObjectStore, method: str, error: BaseException) -> None:
    """Make one method of the store fail.

    Args:
        monkeypatch: Pytest's patch fixture.
        store: The store.
        method: The method.
        error: The error.
    """

    def fail(*_args: Any) -> None:
        """Fail."""
        raise error

    monkeypatch.setattr(store, method, fail)


def test_a_skill_never_puts_its_archive_into_the_database(engine: Engine, store: LocalObjectStore) -> None:
    """A new and a replaced skill have only a key, and each step leaves exactly the object of the row."""
    skill_id = _add(engine, "greet", "One")
    ((archive, first),) = _rows(engine)
    assert archive is None
    assert store.list("") == [first]

    replace_skill(engine, _OWNER, skill_id, _skill("greet", "One").digest, _skill("greet", "Two"), written_by="web")
    ((archive, second),) = _rows(engine)
    assert archive is None
    assert second != first
    assert store.list("") == [second]
    assert _texts(engine) == {skill_id: "Two"}

    delete_skill(engine, _OWNER, skill_id)
    assert store.list("") == []


def test_a_failed_upload_changes_nothing(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the object there is no new row, and the old version stays."""
    skill_id = _add(engine, "greet", "One")
    _break(monkeypatch, store, "put", OSError("no space"))

    with pytest.raises(OSError, match="no space"):
        _add(engine, "other", "Other")
    with pytest.raises(OSError, match="no space"):
        replace_skill(engine, _OWNER, skill_id, _skill("greet", "One").digest, _skill("greet", "Two"), written_by="web")

    assert _texts(engine) == {skill_id: "One"}
    assert len(store.list("")) == 1


def test_a_refused_write_leaves_no_object(engine: Engine, store: LocalObjectStore) -> None:
    """A name that is taken, a quota that is full and an old version each delete the new object at once."""
    skill_id = _add(engine, "greet", "One")

    def full(_size: int, _connection: Any) -> None:
        """Refuse the size."""
        raise DomainError("user.storage.quota_exceeded", status=409)

    with pytest.raises(DomainError):
        _add(engine, "greet", "Two")
    with pytest.raises(DomainError):
        store_skill(engine, _OWNER, _skill("other", "Other"), written_by="web", check_room=full)
    with pytest.raises(DomainError):
        replace_skill(engine, _OWNER, skill_id, "0" * 64, _skill("greet", "Two"), written_by="web")

    assert _texts(engine) == {skill_id: "One"}
    assert len(store.list("")) == 1


def test_the_sweep_deletes_what_an_unknown_commit_and_a_failed_delete_left(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An object without a row goes after an hour. A young one and the object of a row stay."""
    skill_id = _add(engine, "greet", "One")
    gone_id = _add(engine, "gone", "Gone")

    def lose(_connection: Any) -> None:
        """Lose the connection at the commit."""
        raise OSError("connection lost")

    event.listen(engine, "commit", lose)
    with pytest.raises(OSError, match="lost"):
        _add(engine, "other", "Other")
    event.remove(engine, "commit", lose)
    with monkeypatch.context() as broken:
        _break(broken, store, "delete", OSError("the store is gone"))
        delete_skill(engine, _OWNER, gone_id)
    assert len(store.list("")) == 3

    assert sweep_orphans(engine) == 0
    assert len(store.list("")) == 3
    monkeypatch.setattr(account_files, "ORPHAN_SECONDS", 0)
    assert sweep_orphans(engine) == 2
    assert _texts(engine) == {skill_id: "One"}
    assert store.list("") == [_rows(engine)[0][1]]


def test_a_foreign_file_does_not_stop_the_sweep(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A file without a write time in its name stays, with a warning. The orphans of both folders go."""
    monkeypatch.setattr(account_files, "ORPHAN_SECONDS", 0)
    foreign = [f"{SKILL_PREFIX}.DS_Store", f"{EXPORT_PREFIX}notes.txt"]
    for key in (*foreign, new_key(SKILL_PREFIX), new_key(EXPORT_PREFIX)):
        store.put(key, b"x")
    assert sweep_orphans(engine) == 2
    assert store.list("") == sorted(foreign)
    assert all(key in caplog.text for key in foreign)


def test_a_failed_delete_does_not_stop_the_sweep(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The later objects of both folders go now, and the next sweep deletes the one that failed."""
    monkeypatch.setattr(account_files, "ORPHAN_SECONDS", 0)
    keys = [new_key(SKILL_PREFIX), new_key(SKILL_PREFIX), new_key(EXPORT_PREFIX)]
    for key in keys:
        store.put(key, b"x")
    locked = min(keys[:2])
    delete = store.delete

    def fail_one(key: str) -> None:
        """Fail for one object.

        Args:
            key: The object.

        Raises:
            OSError: For the locked object.
        """
        if key == locked:
            raise OSError("locked")
        delete(key)

    with monkeypatch.context() as patch:
        patch.setattr(store, "delete", fail_one)
        assert sweep_orphans(engine) == 2
    assert store.list("") == [locked]
    assert locked in caplog.text
    assert sweep_orphans(engine) == 1


@pytest.mark.parametrize("step", ["put", "stored", "get", "commit", "committed"])
@pytest.mark.parametrize("skill", [0, 1, 2])
def test_a_stop_in_the_middle_of_the_move_loses_no_skill(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch, step: str, skill: int
) -> None:
    """The server stops at each step of each skill. Every skill can be read, and the next pass ends the move."""
    skills = _old_skills(engine, store)
    used = compute_user_storage(engine, _OWNER).total
    calls: list[int] = []

    def stop_at(before: bool, real: Callable[..., Any]) -> Callable[..., Any]:
        """Stop the server at the chosen skill, before or after the real call.

        Args:
            before: Whether the real call does not run.
            real: The method.

        Returns:
            The method that stops.
        """

        def call(*args: Any) -> Any:
            """Run or stop.

            Args:
                *args: The arguments of the method.

            Returns:
                The answer of the method.
            """
            calls.append(1)
            if before and len(calls) == skill + 1:
                raise _ServerStoppedError
            answer = real(*args)
            if len(calls) == skill + 1:
                raise _ServerStoppedError
            return answer

        return call

    with monkeypatch.context() as patch:
        if step in {"put", "stored"}:
            patch.setattr(store, "put", stop_at(step == "put", store.put))
        elif step == "get":
            patch.setattr(store, "get", stop_at(True, store.get))
        elif step == "commit":
            stop = stop_at(True, lambda _connection: None)
            event.listen(engine, "commit", stop)
        else:
            patch.setattr(account_files, "discard", stop_at(True, account_files.discard))
        with pytest.raises(_ServerStoppedError):
            move_skill_archives(engine)
        if step == "commit":
            event.remove(engine, "commit", stop)

    assert _texts(engine) == skills
    done = skill + (step == "committed")
    assert move_skill_archives(engine) == 3 - done
    assert _texts(engine) == skills
    assert all(archive is None and key for archive, key in _rows(engine))
    assert compute_user_storage(engine, _OWNER).total == used
    assert move_skill_archives(engine) == 0
    monkeypatch.setattr(account_files, "ORPHAN_SECONDS", 0)
    sweep_orphans(engine)
    assert store.list("") == sorted(cast(str, key) for _, key in _rows(engine))
    assert _texts(engine) == skills


def test_every_skill_can_be_read_at_each_step_of_the_move(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read before and after each upload and each commit finds every skill."""
    skills = _old_skills(engine, store)
    put, discard = store.put, account_files.discard
    reads = []

    def check() -> None:
        """Read every skill."""
        assert _texts(engine) == skills
        reads.append(1)

    def put_and_check(key: str, data: bytes) -> None:
        """Read around the upload.

        Args:
            key: The key.
            data: The object.
        """
        check()
        put(key, data)
        check()

    def check_and_discard(keys: Any) -> None:
        """Read after the commit.

        Args:
            keys: The old objects.
        """
        check()
        discard(keys)

    monkeypatch.setattr(store, "put", put_and_check)
    monkeypatch.setattr(account_files, "discard", check_and_discard)
    assert move_skill_archives(engine) == 3
    assert len(reads) == 9


def test_the_move_keeps_a_bad_copy_out_and_goes_on(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy that reads back with other bytes stays unused, and the other skills still move."""
    skills = _old_skills(engine, store)
    get, calls = store.get, []

    def damage(key: str) -> bytes:
        """Damage the first object.

        Args:
            key: The key.

        Returns:
            The bytes.
        """
        calls.append(1)
        return b"other" if len(calls) == 1 else get(key)

    with monkeypatch.context() as patch:
        patch.setattr(store, "get", damage)
        assert move_skill_archives(engine) == 2
    assert _texts(engine) == skills
    assert move_skill_archives(engine) == 1
    assert _texts(engine) == skills


def test_a_change_during_the_move_wins(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move read version one. A server of the older release then writes version two into the row."""
    skill_id = _add(engine, "greet", "One")
    _write_as_old_release(engine, skill_id, _skill("greet", "One"))
    get = store.get

    def replace_first(key: str) -> bytes:
        """Write the new version while the move checks its copy.

        Args:
            key: The key.

        Returns:
            The bytes.
        """
        _write_as_old_release(engine, skill_id, _skill("greet", "Two"))
        return get(key)

    with monkeypatch.context() as patch:
        patch.setattr(store, "get", replace_first)
        assert move_skill_archives(engine) == 0
    # The row still names the object of version one, but its archive is newer.
    assert _texts(engine) == {skill_id: "Two"}
    assert move_skill_archives(engine) == 1
    assert _texts(engine) == {skill_id: "Two"}
    assert store.list("") == [_rows(engine)[0][1]]


def test_a_read_finds_the_new_version_when_a_change_deletes_the_old_object(
    engine: Engine, store: LocalObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digest and the files are of one version. An object that is really gone is an error, never an empty skill."""
    skill_id = _add(engine, "greet", "One")
    get, new = store.get, _skill("greet", "Two")

    def change_first(key: str) -> bytes:
        """Replace the skill between the read of the row and the read of the object.

        Args:
            key: The key.

        Returns:
            The bytes.
        """
        monkeypatch.setattr(store, "get", get)
        replace_skill(engine, _OWNER, skill_id, _skill("greet", "One").digest, new, written_by="web")
        return get(key)

    monkeypatch.setattr(store, "get", change_first)
    stored = read_skill_archive(engine, AccountSkillModel.id == skill_id)
    assert stored == (new.digest, new.archive)

    store.delete(cast(str, _rows(engine)[0][1]))
    with pytest.raises(KeyError):
        read_skill_archive(engine, AccountSkillModel.id == skill_id)
    assert read_skill_archive(engine, AccountSkillModel.id == "other") is None


def test_the_store_of_each_kind_of_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A deployment needs its bucket, the Mac app uses its folder, and each development database has its own folder."""
    monkeypatch.setattr(settings, "tree_bucket", None)
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "app_environment", None)
    monkeypatch.setattr(account_files, "DEV_ROOT", tmp_path / "dev")
    for name in ("one", "two"):
        monkeypatch.setattr(settings, "remote_db_url", SecretStr(f"postgresql://localhost:5432/{name}"))
        account_store().put(f"{SKILL_PREFIX}{name}", b"x")
        assert account_store().list("") == [f"{SKILL_PREFIX}{name}"]
    assert len(list((tmp_path / "dev").iterdir())) == 2

    monkeypatch.setattr(settings, "app_environment", "staging")
    with pytest.raises(RuntimeError, match="SKYNET_TREE_BUCKET"):
        account_store()

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "mac"))
    account_store().put("account-skills/a", b"x")
    assert (tmp_path / "mac/objects/account-skills/a").read_bytes() == b"x"

    account_files._bucket_store.cache_clear()
    monkeypatch.setattr(settings, "tree_bucket", "fake-bucket")
    monkeypatch.setattr("core.storage.object_store.boto3", type("Boto", (), {"client": staticmethod(lambda _n: None)}))
    try:
        assert isinstance(account_store(), S3ObjectStore)
    finally:
        account_files._bucket_store.cache_clear()
