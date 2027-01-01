"""Tests for the one-time copy of the place of new chats. The engine is a fake."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local.t3 import engine, new_chat_place
from core.local.t3.client import T3EngineError


class _Engine:
    """An engine with a general place and the places of its projects."""

    def __init__(self) -> None:
        """Start without choices."""
        self.general: str | None = None
        self.projects: dict[str, str] = {}
        self.broken: set[str] = set()

    async def call(self, group: str, method: str, *args: Any) -> Any:
        """Answer the four calls of the copy.

        Args:
            group: The method's group.
            method: The method.
            *args: Its arguments.

        Returns:
            The state after the call.

        Raises:
            T3EngineError: The project is broken.
        """
        if group == "worktrees":
            if method == "changeSettings":
                self.general = args[0]["envMode"]
            return {"envMode": self.general}
        assert group == "projectRules"
        if args[0] in self.broken:
            raise T3EngineError("internal", "no")
        if method == "change":
            self.projects[args[0]] = args[1]["set"]["envMode"]
        return {"own": ["envMode"] if args[0] in self.projects else []}


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Store a general place, and a place for two projects and for one that is not there.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The three project folders.
    """
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    paths = [str(tmp_path / name) for name in ("one", "two", "gone")]
    for path in paths[:2]:
        Path(path).mkdir()
    modes: list[dict[str, Any]] = [{"default_env_mode": "local"}, {"default_env_mode": "worktree"}]
    projects = {**dict(zip(paths, [*modes, modes[1]], strict=True)), "/none": {"setup_command": "make"}}
    stored = {"settings": {"default_env_mode": "worktree"}, "projects": projects}
    (state / "worktrees.json").write_text(json.dumps(stored), encoding="utf-8")
    return paths


async def _sync(fake: _Engine) -> None:
    """Run the copy against the fake."""
    await new_chat_place.sync(fake)  # ty: ignore[invalid-argument-type]


async def test_the_engine_gets_each_choice_once(folders: list[str]) -> None:
    """A later reset in the engine stays, and a folder that comes back gets its turn."""
    fake = _Engine()
    await engine._sync_choices(fake)  # ty: ignore[invalid-argument-type]
    one, two, gone = folders
    assert (fake.general, fake.projects) == ("worktree", {one: "local", two: "worktree"})
    fake.general, fake.projects = None, {}
    await asyncio.to_thread(Path(gone).mkdir)
    await _sync(fake)
    assert (fake.general, fake.projects) == (None, {gone: "worktree"})


async def test_a_choice_of_the_engine_wins(folders: list[str]) -> None:
    """The copy never replaces a newer value."""
    fake = _Engine()
    fake.general, fake.projects = "local", {folders[1]: "local"}
    await _sync(fake)
    assert (fake.general, fake.projects) == ("local", {folders[0]: "local", folders[1]: "local"})


async def test_a_failed_project_is_tried_again_and_stops_no_other(folders: list[str]) -> None:
    """Only the copied projects are noted."""
    fake = _Engine()
    fake.broken = {folders[0]}
    with pytest.raises(T3EngineError):
        await _sync(fake)
    assert fake.projects == {folders[1]: "worktree"}
    fake.broken = set()
    await _sync(fake)
    assert fake.projects == {folders[0]: "local", folders[1]: "worktree"}


async def test_without_a_stored_choice_the_engine_keeps_its_own_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default of the file is no choice of the user."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    fake = _Engine()
    await _sync(fake)
    assert (fake.general, fake.projects) == (None, {})
    assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == []


async def test_an_engine_in_wsl_keeps_its_own_choices(folders: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored folders are on Windows, and the engine on Windows still gets each choice later."""
    fake = _Engine()
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    await _sync(fake)
    assert (fake.general, fake.projects) == (None, {})
    monkeypatch.setattr(settings, "engine_wsl_distro", "")
    await _sync(fake)
    assert (fake.general, fake.projects) == ("worktree", {folders[0]: "local", folders[1]: "worktree"})
