"""Tests for a chat's change on Windows, where the disk holds no executable bit.

The test runs two times: on any system with the Windows branch switched on, and on real Windows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.connectors import github_repo
from core.platform_compat import IS_WINDOWS
from core.service_gateway.agents import chat_repo_publish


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
