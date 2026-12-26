"""Tests for the run's draft files: the request's path rules and their writes over the pinned tree."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from ...models.blackbox import DRAFT_FILE_BYTES, BlackboxRepoSource
from ...tests.windows_paths import act_as_junction, make_junction, on_windows, short_name
from .. import repo_drafts
from ..repo_drafts import DraftFileError, apply_to_archive, clean_drafts, write_to_checkout


def _source(drafts: dict[str, str]) -> BlackboxRepoSource:
    """Build a repository source that carries draft files.

    Args:
        drafts: Repository path to file text.

    Returns:
        The validated source.
    """
    return BlackboxRepoSource(repository="acme/app", editable_paths=["src"], draft_files=drafts)


def _archive(root: Path, files: dict[str, str], links: dict[str, str] | None = None) -> Path:
    """Pack a tree the way the fetch packs it.

    Args:
        root: Folder the archive goes in.
        files: Root-relative path to text; each file gets mode 0o755.
        links: Root-relative link path to its target.

    Returns:
        The archive.
    """
    archive = root / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            packed.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            packed.addfile(info)
    return archive


def _read(archive: Path) -> dict[str, tuple[str, int]]:
    """Read every regular file of an archive.

    Args:
        archive: Packed tree.

    Returns:
        Path to its text and mode.
    """
    with tarfile.open(archive) as packed:
        return {
            member.name: (packed.extractfile(member).read().decode(), member.mode)  # type: ignore[union-attr]
            for member in packed.getmembers()
            if member.isreg()
        }


def test_the_request_keeps_clean_draft_paths() -> None:
    """A draft path loses its outer spaces and trailing slash; its text stays as it is."""
    assert _source({" src/app.py ": "x = 2\n"}).draft_files == {"src/app.py": "x = 2\n"}


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "../x", "src/../../x", "a\\b", ".git/config", "src/.GIT/hooks/post", "a//b", "./a", "a\x00b", ""],
)
def test_the_request_refuses_a_path_outside_the_repository_or_in_git(path: str) -> None:
    """An absolute, escaping, odd or .git path never reaches the run."""
    with pytest.raises(ValidationError, match=r"path|\.git folder"):
        _source({path: "x"})


def test_the_request_refuses_two_names_for_one_file_and_too_large_files() -> None:
    """Two paths that clean to one file, one file over the cap and text that is not UTF-8 are refused."""
    with pytest.raises(ValidationError, match="twice"):
        _source({"a.py": "1", "a.py/": "2"})
    with pytest.raises(ValidationError):
        _source({"a.py": "x" * (DRAFT_FILE_BYTES + 1)})
    with pytest.raises(ValidationError):
        _source({"a.py": "\ud800"})


def test_a_draft_under_another_draft_is_refused() -> None:
    """One draft cannot be a file and a folder of another draft at once."""
    with pytest.raises(DraftFileError, match="under another draft"):
        clean_drafts({"src": "x", "src/app.py": "y"})


def test_drafts_replace_and_add_files_in_the_packed_tree(tmp_path: Path) -> None:
    """A draft replaces an existing file and keeps its mode, and adds a new file next to the others."""
    archive = _archive(tmp_path, {"src/app.py": "x = 1\n", "README.md": "hi\n"})

    apply_to_archive(archive, {"src/app.py": "x = 2\n", "src/new/mod.py": "y = 3\n"})

    assert _read(archive) == {
        "src/app.py": ("x = 2\n", 0o755),
        "README.md": ("hi\n", 0o755),
        "src/new/mod.py": ("y = 3\n", 0o644),
    }


def test_no_drafts_leave_the_packed_tree_as_it_is(tmp_path: Path) -> None:
    """A run without drafts does not repack its tree."""
    archive = _archive(tmp_path, {"a.py": "1"})
    before = archive.read_bytes()

    apply_to_archive(archive, None)
    apply_to_archive(archive, {})

    assert archive.read_bytes() == before


@pytest.mark.parametrize(
    ("drafts", "readonly", "refusal"),
    [
        ({"linked/x.py": "1"}, (), "under a link or a file"),
        ({"a.py/x.py": "1"}, (), "under a link or a file"),
        ({"linked": "1"}, (), "a link or a folder"),
        ({"src": "1"}, (), "a link or a folder"),
        ({"deep": "1"}, (), "a link or a folder"),
        ({"vendor/lib/x.py": "1"}, ("vendor/lib",), "read-only"),
    ],
)
def test_a_draft_never_follows_a_link_or_changes_a_read_only_path(
    tmp_path: Path, drafts: dict[str, str], readonly: tuple[str, ...], refusal: str
) -> None:
    """A draft through a link, over a link or folder, under a file, or in a submodule is refused; the tree stays."""
    archive = _archive(tmp_path, {"a.py": "1", "src/app.py": "x", "deep/er/x.py": "y"}, links={"linked": "/etc"})
    before = archive.read_bytes()

    with pytest.raises(DraftFileError, match=refusal):
        apply_to_archive(archive, drafts, readonly)

    assert archive.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["tree.tgz"]


def test_drafts_write_into_a_checkout(tmp_path: Path) -> None:
    """The checkout gets each draft file, in new folders where needed."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n")

    written = write_to_checkout(tmp_path, {"src/app.py": "x = 2\n", "docs/new.md": "new\n"})

    assert written == ["src/app.py", "docs/new.md"]
    assert (tmp_path / "src/app.py").read_text() == "x = 2\n"
    assert (tmp_path / "docs/new.md").read_text() == "new\n"


def test_a_draft_in_another_letter_case_keeps_the_name_of_the_file(tmp_path: Path) -> None:
    """A draft of ``Foo.py`` changes ``foo.py`` and does not rename it on a disk that ignores letter case."""
    (tmp_path / "foo.py").write_text("old\n")
    (tmp_path / "other.py").write_text("other\n")
    if not (tmp_path / "FOO.PY").exists():
        pytest.skip("this disk does not ignore letter case")
    write_to_checkout(tmp_path, {"Foo.py": "new\n"})
    assert sorted(path.name for path in tmp_path.iterdir()) == ["foo.py", "other.py"]
    assert (tmp_path / "foo.py").read_text() == "new\n"


def test_a_checkout_draft_never_follows_a_link(tmp_path: Path) -> None:
    """A draft through a linked folder or over a linked file is refused and writes nothing."""
    outside = tmp_path / "outside"
    outside.mkdir()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "linked").symlink_to(outside)
    (checkout / "file").symlink_to(outside / "target.txt")

    with pytest.raises(DraftFileError):
        write_to_checkout(checkout, {"linked/x.py": "1"})
    with pytest.raises(DraftFileError):
        write_to_checkout(checkout, {"file": "1"})

    assert list(outside.iterdir()) == []


def test_a_checkout_draft_never_changes_a_read_only_path(tmp_path: Path) -> None:
    """A draft in a submodule or over a Git LFS file is refused and writes nothing."""
    (tmp_path / "vendor/lib").mkdir(parents=True)

    with pytest.raises(DraftFileError, match="read-only"):
        write_to_checkout(tmp_path, {"src/ok.py": "1", "vendor/lib/x.py": "1"}, ("vendor/lib",))

    assert not (tmp_path / "src").exists()
    assert list((tmp_path / "vendor/lib").iterdir()) == []


def test_drafts_that_push_the_tree_over_the_size_cap_are_refused(tmp_path: Path) -> None:
    """The fetch checks the size before the drafts, so the repack checks it again; the tree stays."""
    archive = _archive(tmp_path, {"a.py": "1"})
    before = archive.read_bytes()
    # Random text does not compress, so the repacked tree grows past the cap.
    noise = "".join(f"{index:08x}" for index in range(4096))

    with pytest.raises(DraftFileError, match="larger than"):
        apply_to_archive(archive, {"big.txt": noise}, max_bytes=len(before) + 1024)

    assert archive.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["tree.tgz"]


def test_deleted_paths_leave_the_packed_tree_and_a_missing_one_is_no_error(tmp_path: Path) -> None:
    """A deleted draft path is removed with the drafts written; a path the tree lacks changes nothing (SKY-997)."""
    archive = _archive(tmp_path, {"a.py": "a\n", "src/b.py": "b\n"})

    apply_to_archive(archive, {"c.py": "c\n"}, deleted=["src/b.py", "missing.py"])

    assert set(_read(archive)) == {"a.py", "c.py"}


def test_a_deleted_path_that_is_read_only_a_link_or_written_is_refused(tmp_path: Path) -> None:
    """Only a regular file the draft does not write can be deleted."""
    archive = _archive(tmp_path, {"a.py": "a\n", "lfs/big.bin": "x"}, links={"link.py": "a.py"})
    for deleted, drafts, readonly in [
        (["lfs/big.bin"], {}, ["lfs"]),
        (["link.py"], {}, []),
        (["a.py"], {"a.py": "b\n"}, []),
    ]:
        with pytest.raises(DraftFileError):
            apply_to_archive(archive, drafts, readonly, deleted=deleted)
    assert set(_read(archive)) == {"a.py", "lfs/big.bin"}


def test_deleted_paths_leave_a_checkout(tmp_path: Path) -> None:
    """The checkout loses the deleted file, a missing one is no error, and a folder is refused."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "old.py").write_text("old\n")
    (tmp_path / "keep.py").write_text("k\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "x.py").write_text("x\n")

    write_to_checkout(tmp_path, {"new.py": "n\n"}, deleted=["src/old.py", "keep.py/x", "missing.py"])

    assert not (tmp_path / "src").exists()
    assert (tmp_path / "keep.py").read_text() == "k\n"
    assert (tmp_path / "new.py").read_text() == "n\n"
    with pytest.raises(DraftFileError):
        write_to_checkout(tmp_path, {}, deleted=["lib"])


def test_a_deleted_file_can_become_a_folder_and_an_emptied_folder_a_file_in_the_packed_tree(tmp_path: Path) -> None:
    """The deletes apply first, so a file swapped with a folder, either way round, stages (SKY-997)."""
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        # The fetch can list folders as their own members; an emptied one must leave, an empty one stays.
        for name in ["pkg", "pkg/sub", "empty"]:
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            packed.addfile(info)
        for name, text in {"config": "c\n", "pkg/sub/a.py": "a\n", "keep.py": "k\n"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            packed.addfile(info, io.BytesIO(text.encode()))

    apply_to_archive(archive, {"config/a.py": "x\n", "pkg": "p\n"}, deleted=["config", "pkg/sub/a.py"])

    assert {name: text for name, (text, _) in _read(archive).items()} == {
        "config/a.py": "x\n",
        "pkg": "p\n",
        "keep.py": "k\n",
    }
    with tarfile.open(archive) as packed:
        assert sorted(member.name for member in packed.getmembers() if member.isdir()) == ["empty"]


def test_a_folder_with_files_left_still_cannot_become_a_file_in_the_packed_tree(tmp_path: Path) -> None:
    """A folder that keeps a file after the deletes stays a folder, so a draft file on its path is refused."""
    archive = _archive(tmp_path, {"pkg/a.py": "a\n", "pkg/b.py": "b\n"})

    with pytest.raises(DraftFileError, match="a link or a folder"):
        apply_to_archive(archive, {"pkg": "p\n"}, deleted=["pkg/a.py"])


def test_a_deleted_file_can_become_a_folder_and_an_emptied_folder_a_file_in_a_checkout(tmp_path: Path) -> None:
    """The checkout takes both swaps too, and a folder that keeps a file stays a folder."""
    (tmp_path / "config").write_text("c\n")
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "sub" / "a.py").write_text("a\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "a.py").write_text("a\n")
    (tmp_path / "lib" / "b.py").write_text("b\n")

    written = write_to_checkout(tmp_path, {"config/a.py": "x\n", "pkg": "p\n"}, deleted=["config", "pkg/sub/a.py"])

    assert sorted(written) == ["config/a.py", "pkg"]
    assert (tmp_path / "config" / "a.py").read_text() == "x\n"
    assert (tmp_path / "pkg").read_text() == "p\n"
    with pytest.raises(DraftFileError, match="a link or a folder"):
        write_to_checkout(tmp_path, {"lib": "l\n"}, deleted=["lib/a.py"])


@on_windows
def test_windows_writes_no_draft_through_a_trick_path(tmp_path: Path) -> None:
    """Refuse a junction, a stream, a device and a backslash, and still write a Hebrew name.

    Args:
        tmp_path: The scratch folder.
    """
    outside, checkout = tmp_path / "outside", tmp_path / "checkout"
    outside.mkdir()
    checkout.mkdir()
    make_junction(checkout / "door", outside)
    for name in ("door/x.py", "a.txt:stream", "NUL", "..\\outside\\x.py", "x.py."):
        with pytest.raises(DraftFileError):
            write_to_checkout(checkout, {name: "1"})
    assert [path.name for path in checkout.iterdir()] == ["door"]
    assert list(outside.iterdir()) == []
    name = "\u05e9\u05dc\u05d5\u05dd.txt"
    assert write_to_checkout(checkout, {name: "1"}) == [name]


def test_no_draft_or_delete_goes_through_a_simulated_junction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a write and a delete below a junction, which ``is_symlink`` does not see.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """
    door = tmp_path / "door"
    door.mkdir()
    (door / "x.py").write_text("1")
    act_as_junction(monkeypatch, door)
    assert not door.is_symlink()
    with pytest.raises(DraftFileError, match="under a link"):
        write_to_checkout(tmp_path, {"door/x.py": "2"})
    with pytest.raises(DraftFileError, match="a link"):
        write_to_checkout(tmp_path, {}, deleted=["door/x.py"])
    assert (door / "x.py").read_text() == "1"


@on_windows
def test_windows_deletes_no_file_through_a_junction(tmp_path: Path) -> None:
    """Refuse a delete below a real junction.

    Args:
        tmp_path: The scratch folder.
    """
    outside, checkout = tmp_path / "outside", tmp_path / "checkout"
    outside.mkdir()
    checkout.mkdir()
    (outside / "x.py").write_text("1")
    make_junction(checkout / "door", outside)
    with pytest.raises(DraftFileError, match="a link"):
        write_to_checkout(checkout, {}, deleted=["door/x.py"])
    assert (outside / "x.py").read_text() == "1"


def test_a_refused_path_stops_every_write_and_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check each path before the first change, so a refused draft changes nothing.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """

    def check(_checkout: Path, path: str) -> None:
        """Refuse one path, as Windows does for a short name.

        Args:
            _checkout: Ignored.
            path: The path.

        Raises:
            OSError: For the short name.
        """
        if path.startswith("GIT~1"):
            raise OSError("The path leads to another place")

    monkeypatch.setattr(repo_drafts, "check_names", check)
    (tmp_path / "old.py").write_text("old")
    with pytest.raises(DraftFileError, match="GIT~1/config"):
        write_to_checkout(tmp_path, {"a.py": "1", "GIT~1/config": "x"}, deleted=["old.py"])
    assert [path.name for path in tmp_path.iterdir()] == ["old.py"]


@on_windows
def test_windows_changes_no_git_file_through_a_short_name(tmp_path: Path) -> None:
    """Refuse a write and a delete below the short name of ``.git``, and keep a real name of that form.

    Args:
        tmp_path: The scratch folder.
    """
    (tmp_path / "plain").mkdir()
    assert write_to_checkout(tmp_path / "plain", {"git~1/config": "x"}) == ["git~1/config"]
    config = tmp_path / ".git" / "config"
    config.parent.mkdir()
    config.write_text("safe")
    short = short_name(config.parent)
    with pytest.raises(DraftFileError):
        write_to_checkout(tmp_path, {"a.py": "1", f"{short}/config": "x"})
    with pytest.raises(DraftFileError):
        write_to_checkout(tmp_path, {}, deleted=[f"{short}/config"])
    assert config.read_text() == "safe"
    assert not (tmp_path / "a.py").exists()


@pytest.mark.parametrize("windows", [False, True])
def test_a_read_only_path_in_another_letter_case_is_refused_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """Compare as the disk does: on Windows ``Vendor`` is ``vendor``.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
        windows: Whether the Windows rule applies.
    """
    monkeypatch.setattr(repo_drafts, "IS_WINDOWS", windows)
    assert repo_drafts._is_readonly("Vendor/LIB/x.py", ("vendor/lib",)) is windows
    assert repo_drafts._is_readonly("vendor/lib/x.py", ("Vendor/Lib",)) is windows
    assert not repo_drafts._is_readonly("vendor/library", ("vendor/lib",))
    if windows:
        with pytest.raises(DraftFileError, match="read-only"):
            write_to_checkout(tmp_path, {"Vendor/lib/x.py": "1"}, ("vendor/lib",))
        assert list(tmp_path.iterdir()) == []


def test_a_write_that_the_disk_refuses_is_a_draft_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Name the path, and do not let the raw disk error out.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """

    def refuse(*_args: object) -> int:
        """Refuse the new file.

        Args:
            *_args: Ignored.

        Raises:
            PermissionError: Always.
        """
        raise PermissionError("Access is denied")

    monkeypatch.setattr(repo_drafts, "create_file", refuse)
    with pytest.raises(DraftFileError, match=r"a\.py cannot be written"):
        write_to_checkout(tmp_path, {"a.py": "1"})
