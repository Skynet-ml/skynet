"""Tests for a candidate's patch on Windows, where the disk holds no executable bit and no git link.

Each test runs two times: on any system with the Windows branch switched on, and on real Windows.
"""

from __future__ import annotations

import base64
import io
import os
import tarfile
import tempfile
from pathlib import Path
from typing import Any, cast

import pytest

from core.connectors import github_repo
from core.platform_compat import IS_WINDOWS
from core.service_gateway.optimization.blackbox import repo_tree
from core.storage.tree_store import TreeStore
from core.worker import loop_host

_SCRIPT = b"#!/bin/sh\necho one\n"
_Tree = dict[str, tuple[int, bytes]]


@pytest.fixture(
    params=[
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("simulated", marks=pytest.mark.skipif(IS_WINDOWS, reason="the real case covers Windows")),
    ],
    autouse=True,
)
def windows(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use real Windows, or switch its branch on with a disk that makes no link.

    Args:
        request: The case.
        tmp_path: Holds the temporary folders of the code under test.
        monkeypatch: Pytest monkeypatch.
    """
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    if request.param == "simulated":

        def no_link(*_arguments: Any, **_options: Any) -> None:
            """Refuse a link, as Windows does for a normal user.

            Args:
                *_arguments: The link.
                **_options: Its options.
            """
            raise OSError(1314, "A required privilege is not held by the client")

        monkeypatch.setattr(repo_tree, "_WINDOWS", True)
        monkeypatch.setattr(github_repo, "IS_WINDOWS", True)
        monkeypatch.setattr(os, "symlink", no_link)


def _tar(files: _Tree, links: dict[str, str]) -> bytes:
    """Pack a tree as the tree store does.

    Args:
        files: Mode and content for each file.
        links: Target for each link.

    Returns:
        The archive.
    """
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tree:
        for name, target in links.items():
            link = tarfile.TarInfo(name)
            link.type, link.linkname = tarfile.SYMTYPE, target
            tree.addfile(link)
        for name, (mode, data) in files.items():
            file = tarfile.TarInfo(name)
            file.mode, file.size = mode, len(data)
            tree.addfile(file, io.BytesIO(data))
    return packed.getvalue()


def _patch(monkeypatch: pytest.MonkeyPatch, base: bytes, candidate: bytes) -> str:
    """Compare two trees.

    Args:
        monkeypatch: Gives the archives in place of a tree store.
        base: The base archive.
        candidate: The candidate archive.

    Returns:
        The patch.
    """
    archives = {"base": base, "candidate": candidate}
    monkeypatch.setattr(loop_host, "tree_to_tar", lambda _trees, _run, tree: archives[tree])
    return loop_host.tree_patch(cast("TreeStore", None), "run", "base", "candidate")


def test_a_candidate_keeps_links_and_modes_and_its_patch_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the edit, the new script and the new mode are in the patch, and it leaves no folder."""
    links = {"docs/link": "../run.sh"}
    base: _Tree = {"run.sh": (0o755, _SCRIPT), "a.txt": (0o644, b"a\r\n"), "tool": (0o644, _SCRIPT)}
    candidate: _Tree = {**base, "a.txt": (0o644, b"b\r\n"), "tool": (0o755, _SCRIPT), "new.sh": (0o755, _SCRIPT)}
    shipped = _tar(base, links)
    patch = _patch(monkeypatch, shipped, _tar(candidate, links))
    assert [line for line in patch.splitlines() if line.startswith("diff ")] == [
        f"diff --git a/{name} b/{name}" for name in ("a.txt", "new.sh", "tool")
    ]
    assert "new file mode 100755" in patch
    assert "old mode 100644\nnew mode 100755" in patch
    assert not list((tmp_path / "temp").iterdir())

    chunk = tmp_path / "chunk"
    chunk.write_text(base64.b64encode(shipped).decode("ascii"), encoding="ascii")
    checkout = repo_tree.unpack_tree([chunk], tmp_path / "tree")
    repo_tree.apply_patch(checkout, patch)
    assert repo_tree.version_patch(checkout) == patch


def test_the_same_tree_gives_no_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A link and a script are no change."""
    tree = _tar({"run.sh": (0o755, _SCRIPT)}, {"link": "run.sh"})
    assert _patch(monkeypatch, tree, tree) == ""


def test_a_candidate_leaves_out_ignored_files_and_shows_a_case_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """An ignored new file is no error, and a name that changes only its case is a change."""
    ignore = (0o644, b"*.log\n")
    base = _tar({".gitignore": ignore, "Readme": (0o644, b"a\n"), "gone": (0o644, b"x\n")}, {})
    after: _Tree = {
        ".gitignore": ignore,
        "README": (0o644, b"a\n"),
        "run.log": (0o644, b"x"),
        "p/__pycache__/m.pyc": (0o644, b"x"),
    }
    patch = _patch(monkeypatch, base, _tar(after, {}))
    assert sorted(line.split(" b/")[1] for line in patch.splitlines() if line.startswith("diff ")) == [
        "README",
        "Readme",
        "gone",
    ]


@pytest.mark.parametrize("after", [{}, {"p/__pycache__/m.pyc": (0o755, b"x")}])
def test_bytecode_that_the_base_tracks_is_never_a_change(monkeypatch: pytest.MonkeyPatch, after: _Tree) -> None:
    """The patch leaves bytecode out, also when the candidate deletes it or changes its mode."""
    kept: _Tree = {"a.txt": (0o644, b"a\n")}
    base = _tar({**kept, "p/__pycache__/m.pyc": (0o644, b"x")}, {})
    assert _patch(monkeypatch, base, _tar({**kept, **after}, {})) == ""
