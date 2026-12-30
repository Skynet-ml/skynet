"""The storage sizes of the desktop app: each part counts once, and the reading changes nothing."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ...config import settings
from ...local import worktrees
from ...local.storage_sizes import folder_size
from ...local.t3.client import T3EngineError
from ...storage.models import Base, ChatWorktreeModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import local_upkeep

KB = 1024


def _write(path: Path, kilobytes: int) -> Path:
    """Write a file that really uses the disk.

    Args:
        path: The file.
        kilobytes: Its size; a multiple of 64 fills whole blocks on every disk.

    Returns:
        The file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(kilobytes * KB))
    return path


@pytest.fixture
def read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:
    """Fill a home, an engine folder and a state folder, and read their sizes over the route.

    Args:
        tmp_path: Holds everything.
        monkeypatch: Points every setting into it.

    Returns:
        A reader; its argument is the engine's answer or its error.
    """
    root = Path(os.path.realpath(tmp_path))
    home, engine_dir, state = root / "home", root / "engine", root / "local"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "engine_data_dir", str(engine_dir))
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    _write(home / ".skynet/worktrees/project/one/a.bin", 64)
    _write(engine_dir / "worktrees/two/b.bin", 128)
    _write(engine_dir / "userdata/attachments/c.bin", 256)
    _write(engine_dir / "userdata/statev2.sqlite", 512)
    _write(engine_dir / "userdata/statev2.sqlite-wal", 512)
    _write(state / "objects/d.bin", 320)
    # The user's own folder for worktrees holds a recorded worktree and something else.
    picked = root / "code"
    recorded = _write(picked / "project/three/e.bin", 192).parent
    _write(picked / "private/f.bin", 1024)
    monkeypatch.setattr(worktrees, "is_managed", lambda path: Path(path).is_relative_to(picked))
    engine = create_engine(f"sqlite:///{root / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for chat, path in (("three", recorded), ("outside", root / "elsewhere")):
            session.add(
                ChatWorktreeModel(
                    conversation_id=chat, username="a", project_path="/p", worktree_path=str(path), branch=chat
                )
            )
        session.commit()
    _write(root / "elsewhere/g.bin", 1024)

    def ask(answer: object) -> dict[str, Any]:
        """Read the sizes.

        Args:
            answer: What the engine says about its database.

        Returns:
            The response.
        """

        async def call(group: str, method: str) -> object:
            """Answer as the engine.

            Args:
                group: The API group.
                method: The method.

            Returns:
                The fixed answer.
            """
            assert (group, method) == ("storage", "database")
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(
            local_upkeep, "get_engine", lambda: SimpleNamespace(client=lambda: SimpleNamespace(call=call))
        )
        app = FastAPI()
        app.include_router(local_upkeep.create_local_upkeep_router(job_store=SimpleNamespace(engine=engine)))
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username="a", role="user", groups=()
        )
        with TestClient(app) as client:
            response = client.get("/local/upkeep/storage")
        assert response.status_code == 200
        return response.json()

    return ask


def test_each_part_counts_once(read: Callable[..., dict[str, Any]], tmp_path: Path) -> None:
    """The worktrees and the database are not in the engine's files, and other folders of the user never count."""
    before = sorted((path, path.stat().st_mtime_ns) for path in tmp_path.rglob("*") if "chat.db" not in path.name)
    assert read({"bytes": 5000, "freeBytes": 1000}) == {
        "worktrees": (64 + 128 + 192) * KB,
        "engine_files": 256 * KB,
        "engine_database": 5000,
        "engine_database_free": 1000,
        "app_files": 320 * KB,
        "app_database": None,
    }
    after = sorted((path, path.stat().st_mtime_ns) for path in tmp_path.rglob("*") if "chat.db" not in path.name)
    assert before == after


@pytest.mark.parametrize("answer", [None, T3EngineError("unavailable", "off")])
def test_the_other_sizes_come_without_the_engine(read: Callable[..., dict[str, Any]], answer: object) -> None:
    """An engine that is off or slow leaves only its database unknown."""
    sizes = read(answer)
    assert sizes["engine_database"] is None
    assert sizes["app_files"] == 320 * KB


def test_a_link_and_a_second_name_of_a_file_add_nothing(tmp_path: Path) -> None:
    """A link out of the folder is not followed, and one file with two names counts once."""
    outside = _write(tmp_path / "outside/big.bin", 1024)
    file = _write(tmp_path / "folder/a.bin", 64)
    (file.parent / "same.bin").hardlink_to(file)
    (file.parent / "linked").symlink_to(outside.parent)
    assert 64 * KB <= folder_size(file.parent) < 128 * KB
    assert folder_size(tmp_path / "missing") == 0
