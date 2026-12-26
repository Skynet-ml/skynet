"""Tests for a chat's change on Windows, where the disk holds no executable bit.

Each test runs two times: on any system with the Windows branch switched on, and on real Windows.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from core.connectors import github_repo
from core.platform_compat import IS_WINDOWS
from core.service_gateway.agents import chat_repo_publish

# 300 characters, and each part is short enough for every disk.
_LONG_FOLDER = "/".join(["folder" * 8] * 6)


@pytest.fixture(
    params=[
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("simulated", marks=pytest.mark.skipif(IS_WINDOWS, reason="the real case covers Windows")),
    ],
    autouse=True,
)
def windows(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use real Windows, or switch its branch on and make the disk forget the executable bit.

    Args:
        request: Gives the case.
        monkeypatch: Pytest monkeypatch.
    """
    if request.param == "simulated":
        for module in (chat_repo_publish, github_repo):
            monkeypatch.setattr(module, "IS_WINDOWS", True)
        monkeypatch.setattr(Path, "chmod", lambda _path, _mode: None)


def test_the_patch_has_the_modes_of_the_repository_and_of_the_edited_copy() -> None:
    """Keep a script's mode after an edit, and show a new script and each changed mode."""
    script = b"#!/bin/sh\r\necho one\r\n"
    base = {"run.sh": script, "gains.sh": script, "loses.sh": script, "gone.sh": script}
    edited = {"run.sh": script + b"echo two\r\n", "gains.sh": script, "loses.sh": script, "new.sh": script}
    executable = ({"run.sh", "loses.sh", "gone.sh"}, {"run.sh", "gains.sh", "new.sh"})

    patch, card = chat_repo_publish._build_patch(base, edited, {*base, *edited}, executable)

    assert {file["path"]: file["note"] for file in card["files"]} == {
        "run.sh": "+1 -0",
        "gains.sh": "+0 -0  mode 100644 \u2192 100755 (executable)",
        "loses.sh": "+0 -0  mode 100755 \u2192 100644",
        "gone.sh": "+0 -2",
        "new.sh": "+2 -0  mode 100755 (executable)",
    }
    assert "deleted file mode 100755" in patch
    assert "new file mode 100755" in patch


@pytest.mark.parametrize("path", [".git./config", "git~1/config", ".git::$INDEX_ALLOCATION/config"])
def test_a_change_cannot_write_into_the_git_folder(path: str) -> None:
    """Refuse a second name of ``.git``, because git runs programs that its config names."""
    with pytest.raises(chat_repo_publish.ChangeRefusedError, match="Windows can keep"):
        chat_repo_publish._build_patch({}, {path: b"[core]\n"}, {path}, (set(), set()))


@pytest.mark.parametrize("data", [b"one\n", b"one\ntwo\n"])
def test_a_name_that_changes_only_its_case_is_a_change(data: bytes) -> None:
    """Git keeps the old name on a disk that ignores case, so the old name must leave the index."""
    _patch, card = chat_repo_publish._build_patch(
        {"a.py": b"one\n"}, {"A.py": data}, {"a.py", "A.py"}, (set(), {"A.py"})
    )
    assert {(file["change"], file["path"]) for file in card["files"]} == {("D", "a.py"), ("A", "A.py")}


def test_a_file_in_a_very_long_folder_can_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each step of the delete uses the form of the path that has no length limit."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    if not IS_WINDOWS:

        def limited(name: str) -> Callable[[Path], Any]:
            """Make a call of ``Path`` refuse a path in the usual form, as Windows does for a long one.

            Args:
                name: The call.

            Returns:
                The call with the limit.
            """
            real = getattr(Path, name)

            def call(path: Path) -> Any:
                """Refuse the usual form.

                Args:
                    path: The path.

                Returns:
                    The result of the real call.
                """
                if ".." not in path.parts:
                    raise FileNotFoundError(path)
                return real(path)

            return call

        # The ".." stands for the extended form.
        monkeypatch.setattr(chat_repo_publish, "long_path", lambda path: path / ".." / path.name)
        monkeypatch.setattr(Path, "iterdir", limited("iterdir"))
        monkeypatch.setattr(Path, "rmdir", limited("rmdir"))
    gone, kept = f"{_LONG_FOLDER}/gone.txt", f"{_LONG_FOLDER}/kept/a.txt"
    base = {gone: b"x\n", kept: b"x\n"}
    _patch, card = chat_repo_publish._build_patch(base, {kept: b"y\n"}, {gone, kept}, (set(), set()))
    assert [file["change"] for file in card["files"]] == ["D", "M"]
    monkeypatch.undo()
    assert not list(tmp_path.iterdir())
