"""Tests for the version checkout on Windows, where the disk holds no executable bit and no git link.

Each test runs two times: on any system with the Windows branch switched on, and on real Windows.
"""

from __future__ import annotations

import base64
import io
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest

from .. import repo_tree
from ..repo_tree import apply_patch, forget_file_stats, reset_tree, unpack_tree, version_patch

# 300 characters, and each part is short enough for every disk.
_LONG_NAME = "/".join([*["תיקייה" * 8] * 6, "קובץ.txt"])
_NEW_SCRIPT = (
    "diff --git a/new.sh b/new.sh\nnew file mode 100755\nindex 0000000..1a24852\n"
    "--- /dev/null\n+++ b/new.sh\n@@ -0,0 +1 @@\n+#!/bin/sh\n"
)
_NEW_LINK = (
    "diff --git a/evil b/evil\nnew file mode 120000\nindex 0000000..3594e94\n"
    "--- /dev/null\n+++ b/evil\n@@ -0,0 +1 @@\n+/etc/passwd\n\\ No newline at end of file\n"
)


@pytest.fixture(
    params=[
        pytest.param(
            "windows",
            marks=[pytest.mark.windows, pytest.mark.skipif(not repo_tree._WINDOWS, reason="needs real Windows")],
        ),
        pytest.param("simulated", marks=pytest.mark.skipif(repo_tree._WINDOWS, reason="the real case covers Windows")),
    ],
    autouse=True,
)
def windows(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the Windows branch, with the settings that the Git for Windows installer writes for the user.

    Args:
        request: The case.
        tmp_path: Holds the user's git config.
        monkeypatch: Pytest monkeypatch.
    """
    config = tmp_path / "user.gitconfig"
    config.write_text(
        "[core]\n\tautocrlf = true\n\tlongpaths = false\n\tsymlinks = true\n\tfileMode = true\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    if request.param == "simulated":
        monkeypatch.setattr(repo_tree, "_WINDOWS", True)


def _chunk(folder: Path, files: dict[str, tuple[int, bytes]], links: dict[str, str]) -> Path:
    """Pack a tree the way a Mac or Linux worker ships it.

    Args:
        folder: Folder for the chunk.
        files: Mode and content for each file.
        links: Target for each link.

    Returns:
        The chunk file.
    """
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tree:
        for name, target in links.items():
            link = tarfile.TarInfo(f"./{name}")
            link.type, link.linkname = tarfile.SYMTYPE, target
            tree.addfile(link)
        for name, (mode, data) in files.items():
            file = tarfile.TarInfo(f"./{name}")
            file.mode, file.size = mode, len(data)
            tree.addfile(file, io.BytesIO(data))
    chunk = folder / "chunk"
    chunk.write_text(base64.b64encode(packed.getvalue()).decode("ascii"), encoding="ascii")
    return chunk


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Unpack a tree with a script, a link, a CRLF file and a long Hebrew name.

    Args:
        tmp_path: Pytest temporary folder.

    Returns:
        The checkout.
    """
    files = {
        "run.sh": (0o755, b"#!/bin/sh\necho one\n"),
        "crlf.txt": (0o644, b"one\r\ntwo\r\n"),
        _LONG_NAME: (0o644, "שלום\n".encode()),
    }
    return unpack_tree([_chunk(tmp_path, files, {"docs/link": "../run.sh"})], tmp_path / "tree")


def _modes(checkout: Path) -> dict[str, str]:
    """Read the mode of each file in the index.

    Args:
        checkout: The checkout.

    Returns:
        The mode for each path.
    """
    return {path: mode for path, (mode, _oid) in repo_tree._index_entries(checkout).items()}


def test_an_unpacked_tree_keeps_modes_and_links_and_has_no_change(checkout: Path) -> None:
    """The base commit is the shipped tree, and the agent's own git sees nothing to commit."""
    shipped = {"run.sh": "100755", "docs/link": "120000", "crlf.txt": "100644", _LONG_NAME: "100644"}
    assert _modes(checkout) == shipped
    assert version_patch(checkout) == ""
    forget_file_stats(checkout)
    assert version_patch(checkout) == ""
    seen = subprocess.run(["git", "status", "--porcelain"], cwd=checkout, check=True, capture_output=True)
    assert seen.stdout == b""


def test_a_version_has_only_the_changed_line_and_applies_again(checkout: Path) -> None:
    """A one-line edit of a script and of a CRLF file makes a one-line patch each, with every byte kept."""
    (checkout / "run.sh").write_bytes(b"#!/bin/sh\necho three\n")
    (checkout / "crlf.txt").write_bytes(b"one\r\nthree\r\n")
    patch = version_patch(checkout)
    assert "mode " not in patch
    assert "-two\r\n+three\r\n" in patch
    assert patch.count("\n+") - patch.count("\n+++") == 2

    reset_tree(checkout)
    assert (checkout / "crlf.txt").read_bytes() == b"one\r\ntwo\r\n"
    apply_patch(checkout, patch)
    assert (checkout / "crlf.txt").read_bytes() == b"one\r\nthree\r\n"
    assert version_patch(checkout) == patch


def test_a_new_script_of_a_patch_stays_executable(checkout: Path) -> None:
    """The disk cannot say that the new file is a script, so the index keeps it."""
    apply_patch(checkout, _NEW_SCRIPT)
    assert _modes(checkout)["new.sh"] == "100755"
    assert "new file mode 100755" in version_patch(checkout)


def test_a_patch_that_changes_a_link_is_refused(checkout: Path) -> None:
    """The link is a text file on disk, and the index still finds it."""
    (checkout / "docs/link").write_bytes(b"/etc/passwd")
    patch = version_patch(checkout)
    assert "120000" in patch
    reset_tree(checkout)
    with pytest.raises(RuntimeError, match="Symlinks are not allowed"):
        apply_patch(checkout, patch)
    assert not (checkout / "docs/link").exists()


def test_a_patch_can_delete_a_link(checkout: Path) -> None:
    """The delete of a shipped link is a normal change."""
    (checkout / "docs/link").unlink()
    patch = version_patch(checkout)
    reset_tree(checkout)
    apply_patch(checkout, patch)
    assert not (checkout / "docs/link").exists()


def test_a_new_link_is_refused_with_and_without_a_repository(checkout: Path, tmp_path: Path) -> None:
    """A folder with no index has no other place that shows the link."""
    plain = tmp_path / "plain"
    plain.mkdir()
    for folder in (checkout, plain):
        with pytest.raises(RuntimeError, match="Symlinks are not allowed"):
            apply_patch(folder, _NEW_LINK)
        assert not (folder / "evil").exists()


def test_a_patch_applies_in_a_folder_with_no_repository(tmp_path: Path) -> None:
    """Some callers score a version in a plain folder."""
    plain = tmp_path / "plain"
    plain.mkdir()
    apply_patch(plain, _NEW_SCRIPT)
    assert (plain / "new.sh").read_bytes() == b"#!/bin/sh\n"


def test_a_tree_with_names_that_windows_cannot_hold_stops(tmp_path: Path) -> None:
    """Two names that differ only in case would lose one file, so the unpack fails."""
    if not repo_tree.case_insensitive(tmp_path):
        pytest.skip("the file system is case-sensitive")
    chunk = _chunk(tmp_path, {"Readme": (0o644, b"a"), "README": (0o644, b"b")}, {})
    with pytest.raises(RuntimeError, match="Windows cannot hold the file name"):
        unpack_tree([chunk], tmp_path / "tree")


@pytest.mark.parametrize("name", ["git~1/config", "GIT~2/config", ".git./config", ".git::$INDEX_ALLOCATION/config"])
def test_a_tree_cannot_write_into_the_git_folder(tmp_path: Path, name: str) -> None:
    """Git runs programs that its config names, so a second name of ``.git`` stops the unpack."""
    chunk = _chunk(tmp_path, {name: (0o644, b"[core]\n")}, {})
    with pytest.raises(RuntimeError, match=r"git's own files|Windows cannot hold"):
        unpack_tree([chunk], tmp_path / "tree")
    assert not list((tmp_path / "tree").iterdir())


@pytest.mark.parametrize("found", [None, "git.exe"])
def test_no_git_gives_a_clear_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, found: str | None) -> None:
    """A missing git, or a git.exe of the current folder, starts nothing."""
    monkeypatch.setattr(repo_tree.shutil, "which", lambda _name: found)
    with pytest.raises(RuntimeError, match="Install Git for Windows"):
        reset_tree(tmp_path)


@pytest.mark.parametrize(
    ("path", "extended"),
    [
        (r"C:\a\tree\.", r"\\?\C:\a\tree"),
        (r"C:\a\.\b\..\tree", r"\\?\C:\a\tree"),
        ("C:/a//tree/", r"\\?\C:\a\tree"),
        (r"\\?\C:\a\tree", r"\\?\C:\a\tree"),
        (r"\\server\share\a\..\tree", r"\\server\share\tree"),
    ],
)
def test_the_extended_path_has_no_part_that_windows_does_not_resolve(path: str, extended: str) -> None:
    """Windows takes this form as it is, so a "." or a "/" in it is an error."""
    assert repo_tree._extended_path(path) == extended


def test_the_unpack_gives_each_entry_its_plain_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Python joins the name to the folder as it is, and the extended form of the folder takes no "." part."""
    archive = tmp_path / "tree.tar"
    with tarfile.open(archive, "w") as tree:
        for name, kind, target in (
            (".", tarfile.DIRTYPE, ""),
            ("./docs", tarfile.DIRTYPE, ""),
            ("./docs/./a.txt", tarfile.REGTYPE, ""),
            ("./docs/b.txt", tarfile.LNKTYPE, "./docs/a.txt"),
        ):
            entry = tarfile.TarInfo(name)
            entry.type, entry.linkname, entry.mode = kind, target, 0o755
            tree.addfile(entry)
    names: list[tuple[str, str]] = []
    real = tarfile.TarFile.extractall

    def extractall(self: tarfile.TarFile, path: Path, *, filter: Any) -> None:
        """Keep the name and the target of each entry that goes to the disk.

        Args:
            self: The archive.
            path: Folder the tree goes in.
            filter: The filter of the code under test.
        """

        def keep(member: tarfile.TarInfo, folder: str) -> tarfile.TarInfo | None:
            """Keep one entry's name.

            Args:
                member: The entry.
                folder: Folder the tree goes in.

            Returns:
                The result of the filter.
            """
            checked = filter(member, folder)
            if checked is not None:
                names.append((checked.name, checked.linkname.replace("\\", "/")))
            return checked

        real(self, path, filter=keep)

    monkeypatch.setattr(tarfile.TarFile, "extractall", extractall)
    destination = tmp_path / "out"
    destination.mkdir()
    with tarfile.open(archive) as tree:
        modes = repo_tree._extract_on_windows(tree, destination)
    # Python 3.12.16 asks the filter again for each folder, after it writes the files.
    assert list(dict.fromkeys(names)) == [("docs", ""), ("docs/a.txt", ""), ("docs/b.txt", "docs/a.txt")]
    assert set(modes) == {"docs/a.txt", "docs/b.txt"}
    assert (destination / "docs" / "b.txt").is_file()
