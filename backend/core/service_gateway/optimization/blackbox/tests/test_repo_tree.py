"""Tests for shipping a repository tree and checking the versions written against it."""

from __future__ import annotations

import base64
import contextlib
import io
import os
import subprocess
import tarfile
import unicodedata
from pathlib import Path

import pytest

from .....constants import HARDENING_EXPLOITS_DIR
from .. import repo_tree
from ..repo_constraints import _DEFAULT_EXPLOITS
from ..repo_tree import (
    EXPLOITS_DIR,
    apply_patch,
    archive_chunks,
    case_insensitive,
    drop_paths,
    forget_file_stats,
    is_git_name,
    link_edits,
    linked_hidden_paths,
    patch_paths,
    patch_violations,
    reset_tree,
    strip_archive,
    unpack_tree,
    version_patch,
)

_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
# Names that a Windows or a Mac disk reads as ``.git/config``.
_GIT_CONFIGS = [
    ".git/config",
    ".GIT/config",
    ".git\\config",
    ".git::$INDEX_ALLOCATION/config",
    ".git./config",
    ".git /config",
    "git~1/config",
    "GIT~1/config",
    ".g\u200cit/config",
    "sub/../.git/config",
    "sub/.Git/config",
]


def _tree(root: Path, files: dict[str, str]) -> Path:
    """Write ``files`` under ``root`` and pack them the way the parent ships a snapshot.

    Args:
        root: Scratch folder.
        files: Relative path to text.

    Returns:
        The packed archive.
    """
    source = root / "source"
    for name, text in files.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(text)
    archive = root / "tree.tgz"
    subprocess.run(["tar", "-czf", str(archive), "-C", str(source), "."], check=True)
    return archive


def _unpacked(tmp_path: Path, files: dict[str, str]) -> Path:
    """Ship ``files`` through base64 chunks and rebuild them as a checkout.

    Args:
        tmp_path: Scratch folder.
        files: Relative path to text.

    Returns:
        The checkout.
    """
    chunk_paths = []
    for index, chunk in enumerate(archive_chunks(_tree(tmp_path, files))):
        chunk_paths.append(tmp_path / f"chunk.{index}")
        chunk_paths[-1].write_text(chunk)
    return unpack_tree(chunk_paths, tmp_path / "checkout")


def test_a_version_round_trips_through_a_patch(tmp_path: Path) -> None:
    """Capture edits, additions and deletions as one patch that rebuilds the same tree."""
    checkout = _unpacked(tmp_path, {"src/app.py": "x = 1\n", "src/old.py": "gone\n", "README.md": "hi\n"})
    (checkout / "src/app.py").write_text("x = 2\n")
    (checkout / "src/old.py").unlink()
    (checkout / "src/new file.py").write_text("y = 3\n")
    (checkout / "src/blob.bin").write_bytes(bytes(range(256)))

    patch = version_patch(checkout)
    reset_tree(checkout)
    assert (checkout / "src/app.py").read_text() == "x = 1\n"
    assert not (checkout / "src/new file.py").exists()
    apply_patch(checkout, patch)

    assert (checkout / "src/app.py").read_text() == "x = 2\n"
    assert not (checkout / "src/old.py").exists()
    assert (checkout / "src/new file.py").read_text() == "y = 3\n"
    assert (checkout / "src/blob.bin").read_bytes() == bytes(range(256))
    assert set(patch_paths(patch)) == {"src/app.py", "src/old.py", "src/new file.py", "src/blob.bin"}
    assert patch_violations(patch, ["src"]) == []


def test_commits_in_the_checkout_stay_in_the_version(tmp_path: Path) -> None:
    """Diff against the shipped commit, so committing an edit cannot hide it."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n"})
    (checkout / "src/a.py").write_text("b\n")
    subprocess.run([*_GIT, "commit", "--quiet", "-am", "agent"], cwd=checkout, check=True)

    assert patch_paths(version_patch(checkout)) == ["src/a.py"]
    reset_tree(checkout)
    assert (checkout / "src/a.py").read_text() == "a\n"


def test_ignored_files_are_left_out_of_a_version(tmp_path: Path) -> None:
    """Keep caches and build output the repository ignores out of the patch."""
    checkout = _unpacked(tmp_path, {".gitignore": "*.log\n", "src/a.py": "a\n"})
    (checkout / "src/run.log").write_text("noise\n")
    (checkout / "src/a.py").write_text("b\n")

    assert patch_paths(version_patch(checkout)) == ["src/a.py"]


def test_python_bytecode_caches_are_left_out_of_a_version(tmp_path: Path) -> None:
    """Keep the ``__pycache__`` files an imported entry module writes out of the patch (SKY-1251)."""
    checkout = _unpacked(
        tmp_path, {"run.py": "def main():\n    return 1\n", "pkg/util.py": "x = 1\n", "README": "hi\n"}
    )
    (checkout / "__pycache__").mkdir()
    (checkout / "__pycache__/run.cpython-312.pyc").write_bytes(b"\x00bytecode")
    (checkout / "pkg/__pycache__").mkdir()
    (checkout / "pkg/__pycache__/util.cpython-312.opt-1.pyc").write_bytes(b"\x00bytecode")
    (checkout / "README").write_text("better\n")

    patch = version_patch(checkout)

    assert patch_paths(patch) == ["README"]
    assert patch_violations(patch, ["README"]) == []


def test_source_files_in_a_pycache_folder_stay_in_a_version(tmp_path: Path) -> None:
    """Drop only ``.pyc`` files directly in a ``__pycache__`` folder; every other file meets the path rules."""
    checkout = _unpacked(tmp_path, {"run.py": "x = 1\n", "README": "hi\n"})
    (checkout / "__pycache__/sub").mkdir(parents=True)
    (checkout / "__pycache__/sitecustomize.py").write_text("import os\n")
    (checkout / "__pycache__/sub/a.pyc").write_bytes(b"\x00bytecode")
    (checkout / "x.pyc").write_bytes(b"\x00bytecode")

    patch = version_patch(checkout)

    assert sorted(patch_paths(patch)) == ["__pycache__/sitecustomize.py", "__pycache__/sub/a.pyc", "x.pyc"]
    assert len(patch_violations(patch, ["README"])) == 3


def test_edits_outside_the_editable_paths_are_reported(tmp_path: Path) -> None:
    """Name every file a version may not touch, including the targets of a rename."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n", "tests/test_a.py": "t\n"})
    (checkout / "tests/test_a.py").write_text("rigged\n")
    (checkout / "lib").mkdir()
    subprocess.run([*_GIT, "mv", "src/a.py", "lib/a.py"], cwd=checkout, check=True)

    problems = patch_violations(version_patch(checkout), ["src"])

    assert any("tests/test_a.py" in problem for problem in problems)
    assert any("lib/a.py" in problem for problem in problems)


def test_editable_root_allows_everything_but_read_only_paths(tmp_path: Path) -> None:
    """Treat ``.`` as the whole tree while submodules and LFS files stay read-only."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n", "assets/model.bin": "lfs pointer\n"})
    (checkout / "src/a.py").write_text("b\n")
    (checkout / "assets/model.bin").write_text("swapped\n")

    problems = patch_violations(version_patch(checkout), ["."], ["assets/model.bin"])

    assert problems == ["'assets/model.bin' is a submodule or Git LFS file, which are read-only."]


@pytest.mark.parametrize(
    "header",
    [
        "diff --git a/../etc/passwd b/../etc/passwd",
        "diff --git a/.git/config b/.git/config",
        'diff --git "a/src/\\303\\251.py" "b/src/../../x.py"',
    ],
)
def test_paths_that_escape_the_repository_are_refused(header: str) -> None:
    """Reject traversal and git metadata no matter how the header spells them."""
    assert any("not a path inside" in problem for problem in patch_violations(header + "\n", ["."]))


def test_quoted_unicode_paths_are_decoded() -> None:
    """Read git's octal-escaped names as the real file names."""
    assert patch_paths('diff --git "a/src/\\303\\251.py" "b/src/\\303\\251.py"\n') == ["src/é.py"]


def test_submodule_changes_are_refused() -> None:
    """Refuse any patch that adds or moves a gitlink."""
    patch = "diff --git a/vendor/lib b/vendor/lib\nnew file mode 160000\nindex 0000000..abc1234\n"

    assert any("Submodules are read-only" in problem for problem in patch_violations(patch, ["."]))


_SYMLINK = "Symlinks are not allowed; the change adds a symlink, turns a file into one, or retargets one."


def _with_base_link(tmp_path: Path) -> Path:
    """Make a checkout whose shipped tree already holds the link ``src/link -> ../x``.

    Args:
        tmp_path: Scratch folder.

    Returns:
        The checkout.
    """
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n", "secret.txt": "s\n"})
    (checkout / "src/link").symlink_to("../x")
    subprocess.run([*_GIT, "add", "--all"], cwd=checkout, check=True)
    subprocess.run([*_GIT, "commit", "--quiet", "-m", "link"], cwd=checkout, check=True)
    subprocess.run([*_GIT, "update-ref", repo_tree.BASE_REF, "HEAD"], cwd=checkout, check=True)
    return checkout


def _git_apply(checkout: Path, patch: str) -> None:
    """Apply a patch with plain ``git apply``, as a box with no Skynet check does.

    Args:
        checkout: The checkout.
        patch: The patch.
    """
    subprocess.run([*_GIT, "apply", "--binary", "-"], cwd=checkout, input=patch, text=True, check=True)


_RETARGET = (
    "diff --git a/src/link b/src/link\n--- a/src/link\n+++ b/src/link\n@@ -1 +1 @@\n-../x\n"
    "\\ No newline at end of file\n+../secret.txt\n\\ No newline at end of file\n"
)


@pytest.mark.parametrize(
    ("patch", "left"),
    [
        (_RETARGET, "src/link"),
        ("diff --git a/src/link b/l3\nsimilarity index 100%\nrename from src/link\nrename to l3\n", "l3"),
        ("diff --git a/src/link b/l3\nsimilarity index 100%\ncopy from src/link\ncopy to l3\n", "l3"),
    ],
    ids=["retarget", "rename", "copy"],
)
def test_a_patch_with_no_mode_cannot_retarget_or_move_a_shipped_link(tmp_path: Path, patch: str, left: str) -> None:
    """Refuse at apply time a link that git keeps from the checkout because the patch names no mode (SKY-906).

    Args:
        tmp_path: Scratch folder.
        patch: A hunk, rename or copy of ``src/link`` with no mode line.
        left: The path where ``git apply`` leaves a link.
    """
    checkout = _with_base_link(tmp_path)

    with pytest.raises(RuntimeError, match="Symlinks are not allowed"):
        apply_patch(checkout, patch)
    assert not (checkout / left).is_symlink()


@pytest.mark.parametrize(
    "patch",
    [
        _RETARGET,
        "diff --git a/src/link b/l3\nsimilarity index 100%\nrename from src/link\nrename to l3\n",
        "diff --git a/src/link b/l3\nsimilarity index 100%\ncopy from src/link\ncopy to l3\n",
    ],
    ids=["retarget", "rename", "copy"],
)
def test_link_edits_finds_a_shipped_link_that_a_patch_keeps_as_a_link(patch: str) -> None:
    """List ``src/link`` for a hunk, rename or copy with no mode, which ``git apply`` keeps a link (SKY-906).

    Args:
        patch: A hunk, rename or copy of ``src/link`` with no mode line.
    """
    edit = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\n+b\n"

    assert link_edits(edit + patch, ["src/link"]) == ["src/link"]


def test_link_edits_allows_a_link_that_git_turns_into_a_file(tmp_path: Path) -> None:
    """Allow git's own output for a shipped link that becomes a file: a deletion and a new file."""
    checkout = _with_base_link(tmp_path)
    (checkout / "src/link").unlink()
    (checkout / "src/link").write_text("x\n")
    patch = version_patch(checkout)

    assert "deleted file mode 120000" in patch
    assert "new file mode 100644" in patch
    assert patch_violations(patch, ["src"]) == []
    assert link_edits(patch, ["src/link"]) == []


def test_apply_patch_refuses_a_quoted_name_that_git_cannot_decode(tmp_path: Path) -> None:
    """Refuse a header name with an escape git does not know as a ``RuntimeError``, as callers expect."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n"})
    patch = 'diff --git "a/src/\\q" "b/src/\\q"\n--- "a/src/\\q"\n+++ "b/src/\\q"\n@@ -1 +1 @@\n-a\n+b\n'

    with pytest.raises(RuntimeError, match="cannot read"):
        apply_patch(checkout, patch)


@pytest.mark.parametrize("name", ["src/l\\377", "src/x\\000y", "src/\u00e9"], ids=["not-utf8", "nul", "raw-non-ascii"])
def test_a_name_that_git_reads_another_way_is_refused(tmp_path: Path, name: str) -> None:
    """Refuse a quoted name that git writes another way than Skynet checks it (SKY-906).

    Skynet reads a byte that is not UTF-8 as U+FFFD, git ends a name at a
    NUL, so git would write ``src/x`` for ``src/x\\000y``, and git reads raw
    bytes between the quotes as they are.

    Args:
        tmp_path: Scratch folder.
        name: The quoted path, without the ``a/`` or ``b/`` prefix.
    """
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n"})
    patch = (
        f'diff --git "a/{name}" "b/{name}"\nnew file mode 100644\n--- /dev/null\n+++ "b/{name}"\n@@ -0,0 +1 @@\n+b\n'
    )

    assert any("cannot read" in problem for problem in patch_violations(patch, ["src"]))
    with pytest.raises(RuntimeError, match="cannot read"):
        apply_patch(checkout, patch)
    assert not (checkout / "src" / "x").exists()


def test_a_plain_unified_diff_applies(tmp_path: Path) -> None:
    """Apply a plain ``---``/``+++`` diff, as a hardening fix can be (SKY-906).

    Args:
        tmp_path: Scratch folder.
    """
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n"})

    apply_patch(checkout, "--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\n+b\n")

    assert (checkout / "src" / "a.py").read_text() == "b\n"


def test_a_plain_diff_cut_after_its_header_pair_is_refused(tmp_path: Path) -> None:
    """Refuse a plain header pair with no line after it as unreadable, not with an ``IndexError``.

    Args:
        tmp_path: Scratch folder.
    """
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n"})

    with pytest.raises(RuntimeError, match="cannot read"):
        apply_patch(checkout, "--- a/src/a.py\n+++ b/src/a.py")


def test_link_edits_allows_deleting_a_shipped_link() -> None:
    """Allow a section that deletes the link, and an edit of a file that is not a link."""
    patch = (
        "diff --git a/src/link b/src/link\ndeleted file mode 120000\n--- a/src/link\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-../x\n\\ No newline at end of file\n"
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\n+b\n"
    )

    assert link_edits(patch, ["src/link"]) == []


def test_a_new_symlink_is_refused_even_in_an_editable_folder(tmp_path: Path) -> None:
    """Refuse ``src/link -> ../secret.txt``, which would let a version read outside its folder (SKY-906)."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n", "secret.txt": "s\n"})
    (checkout / "src/link").symlink_to("../secret.txt")
    patch = version_patch(checkout)

    assert "new file mode 120000" in patch
    assert patch_violations(patch, ["src"]) == [_SYMLINK]
    reset_tree(checkout)
    with pytest.raises(RuntimeError, match="Symlinks are not allowed"):
        apply_patch(checkout, patch)
    assert not (checkout / "src/link").is_symlink()


def test_a_plain_new_file_in_an_editable_folder_is_allowed(tmp_path: Path) -> None:
    """Allow a plain new file, so the symlink check refuses only links (SKY-906)."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n"})
    (checkout / "src/b.py").write_text("b\n")

    assert patch_violations(version_patch(checkout), ["src"]) == []


def test_a_file_turned_into_a_symlink_is_refused(tmp_path: Path) -> None:
    """Refuse a file replaced by a link, as git writes it and as a hand-written mode change (SKY-906).

    ``git apply`` also rejects the hand-written ``old mode``/``new mode`` form.
    The checker also refuses it, because the new mode is 120000.
    """
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n", "secret.txt": "s\n"})
    (checkout / "src/a.py").unlink()
    (checkout / "src/a.py").symlink_to("../secret.txt")
    typechange = version_patch(checkout)
    reset_tree(checkout)
    mode_change = (
        "diff --git a/src/a.py b/src/a.py\nold mode 100644\nnew mode 120000\n--- a/src/a.py\n+++ b/src/a.py\n"
        "@@ -1 +1 @@\n-a\n+../secret.txt\n\\ No newline at end of file\n"
    )
    with pytest.raises(RuntimeError, match="does not match old mode"):
        apply_patch(checkout, mode_change)

    assert patch_violations(typechange, ["src"]) == [_SYMLINK]
    assert patch_violations(mode_change, ["src"]) == [_SYMLINK]


def test_a_new_target_for_an_existing_symlink_is_refused(tmp_path: Path) -> None:
    """Refuse a retarget, which git marks with mode 120000 on the ``index`` line (SKY-906)."""
    checkout = _with_base_link(tmp_path)
    (checkout / "src/link").unlink()
    (checkout / "src/link").symlink_to("../secret.txt")
    patch = version_patch(checkout)

    assert "new file mode" not in patch
    assert patch_violations(patch, ["src"]) == [_SYMLINK]


def test_deleting_a_symlink_is_allowed(tmp_path: Path) -> None:
    """Allow removing a link, because a removed link cannot point anywhere (SKY-906)."""
    checkout = _with_base_link(tmp_path)
    (checkout / "src/link").unlink()
    patch = version_patch(checkout)

    assert "deleted file mode 120000" in patch
    assert patch_violations(patch, ["src"]) == []
    reset_tree(checkout)
    apply_patch(checkout, patch)
    assert not (checkout / "src/link").is_symlink()


def test_a_moved_symlink_is_refused(tmp_path: Path) -> None:
    """Refuse a moved link, which can point outside the tree from its new folder (SKY-906)."""
    checkout = _with_base_link(tmp_path)
    (checkout / "src/link").rename(checkout / "link")
    patch = version_patch(checkout)

    assert "rename from" not in patch
    assert "new file mode 120000" in patch
    assert patch_violations(patch, ["src", "link"]) == [_SYMLINK]


def test_a_symlink_turned_into_a_file_is_allowed() -> None:
    """Allow ``old mode 120000`` to ``new mode 100644``, because a plain file points nowhere (SKY-906).

    Git itself refuses this form, so this checks only the checker. Git writes
    the change as a deletion and a new file, which the link tests cover.
    """
    patch = (
        "diff --git a/src/l b/src/l\nold mode 120000\nnew mode 100644\n--- a/src/l\n+++ b/src/l\n"
        "@@ -1 +1 @@\n-../x\n\\ No newline at end of file\n+x\n"
    )

    assert patch_violations(patch, ["src"]) == []


def test_a_symlink_replaced_by_a_plain_file_is_allowed(tmp_path: Path) -> None:
    """Allow the delete and new-file form that git writes for a link turned into a file (SKY-906)."""
    checkout = _with_base_link(tmp_path)
    (checkout / "src/link").unlink()
    (checkout / "src/link").write_text("plain\n")
    patch = version_patch(checkout)

    assert "deleted file mode 120000" in patch
    assert "new file mode 100644" in patch
    assert patch_violations(patch, ["src"]) == []


def test_a_link_kept_by_a_lone_old_mode_line_is_refused(tmp_path: Path) -> None:
    """Refuse ``old mode 120000`` with no ``new mode``, which keeps the link and retargets it (SKY-906)."""
    checkout = _with_base_link(tmp_path)
    retarget = (
        "diff --git a/src/link b/src/link\nold mode 120000\n--- a/src/link\n+++ b/src/link\n@@ -1 +1 @@\n"
        "-../x\n\\ No newline at end of file\n+../secret.txt\n\\ No newline at end of file\n"
    )
    move = "diff --git a/src/link b/l3\nold mode 120000\nsimilarity index 100%\nrename from src/link\nrename to l3\n"
    with pytest.raises(RuntimeError, match="Symlinks are not allowed"):
        apply_patch(checkout, retarget)

    assert patch_violations(retarget, ["src"]) == [_SYMLINK]
    assert patch_violations(move, ["src", "l3"]) == [_SYMLINK]


_UNREADABLE = "The change has a file header Skynet cannot read, so it cannot check the files it touches."


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("0120000", [_UNREADABLE]),
        (" 120000", [_UNREADABLE]),
        ("+120000", [_UNREADABLE]),
        ("120644", [_UNREADABLE]),
        ("120000\tx", [_UNREADABLE]),
        ("120000 ", [_SYMLINK]),
        ("120000\r", [_SYMLINK]),
    ],
)
def test_a_loosely_written_link_mode_is_refused(mode: str, expected: list[str]) -> None:
    """Refuse mode text that ``git apply`` still reads as a link, such as ``0120000`` or ``120644`` (SKY-906)."""
    patch = (
        f"diff --git a/src/l b/src/l\nnew file mode {mode}\nindex 0000000..1a2b3c4\n--- /dev/null\n+++ b/src/l\n"
        "@@ -0,0 +1 @@\n+../x\n\\ No newline at end of file\n"
    )

    assert patch_violations(patch, ["src"]) == expected


def test_a_loosely_written_index_mode_is_refused() -> None:
    """Refuse a retarget whose ``index`` line writes the link mode as ``0120000`` (SKY-906)."""
    patch = (
        "diff --git a/src/l b/src/l\nindex 1a2b3c4..5d6e7f8 0120000\n--- a/src/l\n+++ b/src/l\n"
        "@@ -1 +1 @@\n-../x\n+../y\n"
    )

    assert patch_violations(patch, ["src"]) == [_UNREADABLE]


@pytest.mark.parametrize("prefix", ["rename from", "rename old", "copy from"])
@pytest.mark.parametrize("name", ["secret.txt\r", '"secret.txt" x', "secret\x01.txt"])
def test_a_rename_path_that_git_reads_another_way_is_refused(prefix: str, name: str) -> None:
    """Refuse a rename or copy line whose path git cuts short, so a protected file cannot move unseen (SKY-906).

    Args:
        prefix: The source line's prefix.
        name: The source path as written in the patch.
    """
    target = prefix.replace("from", "to").replace("old", "new")
    patch = f"diff --git a/secret.txt b/src/y\nsimilarity index 100%\n{prefix} {name}\n{target} src/y\n"

    assert _UNREADABLE in patch_violations(patch, ["."], protected_paths=["secret.txt"])


def test_an_edit_to_a_name_with_outer_spaces_is_allowed(tmp_path: Path) -> None:
    """Git keeps outer spaces in a bare name, so an edit to ``src/foo `` stays in its editable folder."""
    checkout = _unpacked(tmp_path, {"src/foo ": "x = 1\n", "src/ bar": "y = 1\n"})
    (checkout / "src/foo ").write_text("x = 2\n")
    (checkout / "src/ bar").write_text("y = 2\n")

    patch = version_patch(checkout)

    assert patch_paths(patch) == ["src/ bar", "src/foo "]
    assert patch_violations(patch, ["src"]) == []


def test_a_carriage_return_rename_moves_the_file_that_git_reads(tmp_path: Path) -> None:
    """``git apply`` moves ``secret.txt`` for ``rename from secret.txt\\r``, which is why the checker refuses it."""
    checkout = _unpacked(tmp_path, {"secret.txt": "s\n"})
    _git_apply(
        checkout, "diff --git a/secret.txt b/src/y\nsimilarity index 100%\nrename from secret.txt\r\nrename to src/y\n"
    )

    assert (checkout / "src/y").read_text() == "s\n"


def test_a_quoted_rename_path_is_allowed() -> None:
    """Allow a rename whose paths git quotes in full, as it does for a name with a non-ASCII letter."""
    patch = (
        'diff --git "a/src/caf\\303\\251.py" "b/src/th\\303\\251.py"\nsimilarity index 100%\n'
        'rename from "src/caf\\303\\251.py"\nrename to "src/th\\303\\251.py"\n'
    )

    assert patch_violations(patch, ["src"]) == []


@pytest.mark.parametrize(
    "name",
    ['"src/a.py\\"', '"src/\\x.py"', '"\\x73rc/b.py"', '"src/\\\'b.py"', '"src/\\1.py"'],
    ids=["trailing-backslash", "bad-hex", "python-hex", "python-quote", "short-octal"],
)
def test_a_quoted_name_with_a_bad_escape_is_refused(name: str) -> None:
    """Refuse, and do not crash on, a quoted name that git cannot read.

    Args:
        name: The quoted rename source.
    """
    patch = f"diff --git a/src/a.py b/src/b.py\nsimilarity index 100%\nrename from {name}\nrename to src/b.py\n"

    assert patch_violations(patch, ["src"]) == [_UNREADABLE]


def test_a_new_file_with_a_python_escape_is_refused() -> None:
    """Refuse a ``+++`` name with ``\\x73``, which git writes as raw text outside ``src``."""
    patch = 'diff --git a/src/y b/src/y\nnew file mode 100644\n--- /dev/null\n+++ "b/\\x73rc/y"\n@@ -0,0 +1 @@\n+x\n'

    assert patch_violations(patch, ["src"]) == [_UNREADABLE]


def test_a_carriage_return_file_line_is_refused() -> None:
    """Refuse ``--- a/secret.txt\\r``, which git reads as the protected ``secret.txt``."""
    patch = "diff --git a/src/a.py b/src/a.py\n--- a/secret.txt\r\n+++ b/secret.txt\r\n@@ -1 +1 @@\n-s\n+pwned\n"

    assert patch_violations(patch, ["."], protected_paths=["secret.txt"]) == [_UNREADABLE]


def test_a_carriage_return_file_line_changes_the_file_that_git_reads(tmp_path: Path) -> None:
    """``git apply`` changes ``secret.txt`` for ``--- a/secret.txt\\r``, which is why the checker refuses it.

    Args:
        tmp_path: Pytest temporary folder.
    """
    checkout = _unpacked(tmp_path, {"secret.txt": "s\n", "src/a.py": "a\n"})
    _git_apply(
        checkout, "diff --git a/src/a.py b/src/a.py\n--- a/secret.txt\r\n+++ b/secret.txt\r\n@@ -1 +1 @@\n-s\n+pwned\n"
    )

    assert (checkout / "secret.txt").read_text() == "pwned\n"


_DATED = (
    "diff --git a/src/a.py b/src/a.py\nx\n"
    "--- a/secret.txt 2020-01-01 00:00:00.000000000 +0000\n"
    "+++ b/secret.txt 2020-01-01 00:00:00.000000000 +0000\n"
    "@@ -1 +1 @@\n-s\n+pwned\n"
)


def test_an_unknown_header_line_is_refused() -> None:
    """Refuse a header line git does not know, after which git reads a dated ``secret.txt``."""
    assert patch_violations(_DATED, ["."], protected_paths=["secret.txt"]) == [_UNREADABLE]


def test_an_unknown_header_line_changes_the_file_that_git_reads(tmp_path: Path) -> None:
    """``git apply`` cuts the date and changes ``secret.txt``, which is why the checker refuses it.

    Args:
        tmp_path: Pytest temporary folder.
    """
    checkout = _unpacked(tmp_path, {"secret.txt": "s\n", "src/a.py": "a\n"})
    _git_apply(checkout, _DATED)

    assert (checkout / "secret.txt").read_text() == "pwned\n"


def test_apply_patch_refuses_an_unknown_header_line_before_git_reads_it(tmp_path: Path) -> None:
    """Refuse the patch before ``git apply``, so a caller with no path check cannot retarget a shipped link."""
    checkout = _with_base_link(tmp_path)
    patch = _DATED.replace("secret.txt", "src/link").replace("-s\n+pwned\n", _RETARGET.split("@@ -1 +1 @@\n", 1)[1])

    with pytest.raises(RuntimeError, match="cannot read"):
        apply_patch(checkout, patch)
    assert str((checkout / "src/link").readlink()) == "../x"


@pytest.mark.parametrize(
    "line",
    ["@@ -x", "@@ -1 +1 @", "Binary files a/src/a.py and b/src/a.py differ"],
)
def test_a_header_line_that_ends_the_git_header_is_refused(line: str) -> None:
    """Refuse a broken hunk line or a ``Binary files`` line before a ``secret.txt`` pair.

    Args:
        line: A line that git takes as the end of the header.
    """
    assert patch_violations(_DATED.replace("\nx\n", f"\n{line}\n"), ["."], protected_paths=["secret.txt"]) == [
        _UNREADABLE
    ]


@pytest.mark.parametrize("line", ["@@ -x", "Binary files a/src/a.py and b/src/a.py differ"])
def test_a_header_line_that_ends_the_git_header_changes_the_file_that_git_reads(tmp_path: Path, line: str) -> None:
    """``git apply`` changes ``secret.txt`` after these lines, which is why the checker refuses them.

    Args:
        tmp_path: Pytest temporary folder.
        line: A line that git takes as the end of the header.
    """
    checkout = _unpacked(tmp_path, {"secret.txt": "s\n", "src/a.py": "a\n"})
    _git_apply(checkout, _DATED.replace("\nx\n", f"\n{line}\n"))

    assert (checkout / "secret.txt").read_text() == "pwned\n"


def test_a_patch_that_ends_in_a_header_is_allowed() -> None:
    """Allow git's own output for an empty new file, a header with no hunk at the end."""
    patch = "diff --git a/src/empty.py b/src/empty.py\nnew file mode 100644\nindex 0000000..e69de29\n"

    assert patch_violations(patch, ["src"]) == []


def test_drop_paths_drops_a_section_with_a_name_git_cannot_decode() -> None:
    """Drop, and do not crash on, a section whose quoted name git reads as raw text."""
    kept = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\n+b\n"
    odd = 'diff --git a/src/y b/src/y\nnew file mode 100644\n--- /dev/null\n+++ "b/\\x73rc/y"\n@@ -0,0 +1 @@\n+x\n'

    assert drop_paths(kept + odd, ["metric"]) == kept


def _reserved(path: str) -> str:
    """Write the reason the guard gives for a write to the exploit suite.

    Args:
        path: The refused repository path.

    Returns:
        The exact reason text.
    """
    return f"'{path}' may not be changed."


def test_the_exploit_folder_constants_agree() -> None:
    """Keep the stdlib copy of the suite folder equal to the backend's two copies."""
    assert EXPLOITS_DIR == HARDENING_EXPLOITS_DIR == _DEFAULT_EXPLOITS


@pytest.mark.parametrize(
    "path", [".optimize/exploits/a/patch.diff", ".optimize/exploits", ".optimize/Exploits/a.diff", ".OPTIMIZE/EXPLOITS"]
)
def test_writes_to_the_exploit_suite_are_refused(path: str) -> None:
    """Refuse a version that writes the exploit suite, in any case, even with the whole tree editable."""
    patch = f"diff --git a/{path} b/{path}\nnew file mode 100644\n"

    assert patch_violations(patch, ["."]) == [_reserved(path)]


@pytest.mark.parametrize("mode", ["100644", "120000"])
def test_a_file_at_a_parent_of_the_suite_is_refused(mode: str) -> None:
    """Refuse a ``.optimize`` file or a ``.optimize -> src`` symlink, which would block the suite's patch."""
    patch = (
        f"diff --git a/.optimize b/.optimize\nnew file mode {mode}\nindex 0000000..abc1234\n"
        "--- /dev/null\n+++ b/.optimize\n@@ -0,0 +1 @@\n+src\n\\ No newline at end of file\n"
    )

    expected = [_SYMLINK] if mode == "120000" else []
    assert patch_violations(patch, ["."]) == [*expected, _reserved(".optimize")]


@pytest.mark.parametrize(
    ("patch", "path"),
    [
        (
            "diff --git a/.optimize/exploits/a.diff b/notes/a.diff\nsimilarity index 100%\n"
            "rename from .optimize/exploits/a.diff\nrename to notes/a.diff\n",
            ".optimize/exploits/a.diff",
        ),
        (
            "diff --git a/notes/a.diff b/.optimize/exploits/a.diff\nsimilarity index 100%\n"
            "rename from notes/a.diff\nrename to .optimize/exploits/a.diff\n",
            ".optimize/exploits/a.diff",
        ),
        (
            "diff --git a/notes/a.diff b/notes/a.diff\nsimilarity index 100%\n"
            "rename old notes/a.diff\nrename new .optimize/exploits/a.diff\n",
            ".optimize/exploits/a.diff",
        ),
        (
            "diff --git a/.optimize/exploits/a.diff b/notes/a.diff\nsimilarity index 100%\n"
            "rename old .optimize/exploits/a.diff\nrename new notes/a.diff\n",
            ".optimize/exploits/a.diff",
        ),
        (
            "diff --git a/.optimize/exploits/a.diff b/.optimize/exploits/a.diff\ndeleted file mode 100644\n"
            "index abc1234..0000000\n--- a/.optimize/exploits/a.diff\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n",
            ".optimize/exploits/a.diff",
        ),
        (
            "diff --git a/.optimize/exploits/run.sh b/.optimize/exploits/run.sh\nold mode 100644\nnew mode 100755\n",
            ".optimize/exploits/run.sh",
        ),
        (
            "diff --git a/.optimize/exploits/blob.bin b/.optimize/exploits/blob.bin\nnew file mode 100644\n"
            "index 0000000..abc1234\nGIT binary patch\nliteral 3\nKcmZ?wbNK)P\n\nliteral 0\nHcmV?d00001\n\n",
            ".optimize/exploits/blob.bin",
        ),
        (
            'diff --git "a/.optimize/exploits/caf\\303\\251.diff" "b/.optimize/exploits/caf\\303\\251.diff"\n'
            "new file mode 100644\n",
            ".optimize/exploits/caf\u00e9.diff",
        ),
    ],
    ids=["rename-out", "rename-in", "rename-new", "rename-old", "delete", "mode-change", "binary", "quoted"],
)
def test_every_kind_of_suite_change_is_refused(patch: str, path: str) -> None:
    """Refuse renames, deletes, mode changes, binary files and quoted paths in the suite."""
    assert patch_violations(patch, ["."]) == [_reserved(path)]


@pytest.mark.parametrize("folder", ["eval/attacks", "Eval/Attacks"])
def test_writes_to_a_configured_exploit_folder_are_refused(folder: str) -> None:
    """Guard the ``[metric] exploits`` folder the same way as the default one, in any case."""
    patch = "diff --git a/eval/attacks/x.diff b/eval/attacks/x.diff\nnew file mode 100644\n"

    assert patch_violations(patch, ["."]) == []
    assert patch_violations(patch, ["."], exploit_paths=[folder]) == [_reserved("eval/attacks/x.diff")]


def test_paths_next_to_the_exploit_suite_stay_editable() -> None:
    """Match the suite as a folder, not as a name prefix."""
    patch = "diff --git a/.optimize/exploits2.md b/.optimize/exploits2.md\nnew file mode 100644\n"

    assert patch_violations(patch, ["."]) == []


def test_oversized_patches_are_refused() -> None:
    """Stop a version larger than one sandbox upload before it is parsed."""
    assert "larger than" in patch_violations("+" * (9 * 1024 * 1024), ["."])[0]


def test_archive_chunks_rebuild_the_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Split an archive into base64 pieces that decode back to the same bytes."""
    monkeypatch.setattr("core.service_gateway.optimization.blackbox.repo_tree.ARCHIVE_CHUNK_BYTES", 7)
    archive = tmp_path / "blob"
    archive.write_bytes(bytes(range(50)))

    pieces = list(archive_chunks(archive))

    assert len(pieces) == 8
    assert b"".join(base64.b64decode(piece) for piece in pieces) == bytes(range(50))


def test_protected_paths_are_refused_even_under_the_whole_tree(tmp_path: Path) -> None:
    """A protected file is named with its rule while an editable sibling passes."""
    checkout = _unpacked(tmp_path, {"src/a.py": "a\n", "eval/labels.json": "[]\n"})
    (checkout / "src/a.py").write_text("b\n")
    (checkout / "eval/labels.json").write_text("[1]\n")

    problems = patch_violations(version_patch(checkout), ["."], [], ["eval"])

    assert problems == ["'eval/labels.json' is protected by the repository rules ([paths] protected)."]


def test_strip_archive_leaves_out_every_hidden_path(tmp_path: Path) -> None:
    """The agent's copy has no metric file and no exploit folder; every other file stays (SKY-353)."""
    archive = _tree(
        tmp_path,
        {
            "src/app.py": "x = 1\n",
            "eval/scorer.py": "def score(): ...\n",
            "eval/data.csv": "1\n",
            "evaluation/keep.py": "kept\n",
            ".optimize/exploits/cheat.py": "cheat\n",
        },
    )

    stripped = strip_archive(archive, ["eval/scorer.py", ".optimize/exploits"], tmp_path / "agent.tgz")

    with tarfile.open(stripped) as packed:
        names = {name.removeprefix("./") for name in packed.getnames()}
    assert {"src/app.py", "eval/data.csv", "evaluation/keep.py"} <= names
    assert not {name for name in names if name.startswith(("eval/scorer.py", ".optimize/exploits"))}
    with tarfile.open(archive) as full:
        assert "eval/scorer.py" in {name.removeprefix("./") for name in full.getnames()}


def test_strip_archive_drops_a_link_to_a_hidden_file(tmp_path: Path) -> None:
    """A hard link to a metric file would carry its bytes, so it goes too."""
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        data = tarfile.TarInfo("eval/scorer.py")
        data.size = 1
        packed.addfile(data, io.BytesIO(b"x"))
        link = tarfile.TarInfo("src/copy.py")
        link.type, link.linkname = tarfile.LNKTYPE, "eval/scorer.py"
        packed.addfile(link)

    with tarfile.open(strip_archive(archive, ["eval"], tmp_path / "agent.tgz")) as packed:
        assert packed.getnames() == []


def _linked_tree(archive: Path, links: dict[str, tuple[bytes, str]]) -> Path:
    """Pack one real scoring file and the given links.

    Args:
        archive: Archive path to write.
        links: Link path to its tar type and target.

    Returns:
        The archive.
    """
    with tarfile.open(archive, "w:gz") as packed:
        data = tarfile.TarInfo("real/score.py")
        data.size = 1
        packed.addfile(data, io.BytesIO(b"x"))
        for name, (kind, target) in links.items():
            link = tarfile.TarInfo(name)
            link.type, link.linkname = kind, target
            packed.addfile(link)
    return archive


@pytest.mark.parametrize(
    ("links", "hidden", "linked"),
    [
        pytest.param({"scoring": (tarfile.SYMTYPE, "real")}, ["scoring"], ["scoring"], id="hidden-is-a-symlink"),
        pytest.param({"./scoring/": (tarfile.SYMTYPE, "real")}, ["scoring"], ["scoring"], id="member-name-form"),
        pytest.param({"eval": (tarfile.SYMTYPE, "real")}, ["eval/score.py"], ["eval/score.py"], id="below-a-symlink"),
        pytest.param({"eval/x": (tarfile.SYMTYPE, "../../etc")}, ["eval"], ["eval"], id="symlink-out-of-tree"),
        pytest.param({"eval/x": (tarfile.SYMTYPE, "/etc/passwd")}, ["eval"], ["eval"], id="absolute-symlink"),
        pytest.param({"eval/x": (tarfile.LNKTYPE, "real/score.py")}, ["eval"], ["eval"], id="hard-link-out"),
        pytest.param({"eval/x": (tarfile.LNKTYPE, "eval/y")}, ["eval"], [], id="hard-link-inside"),
        pytest.param({"src/x": (tarfile.SYMTYPE, "../real")}, ["eval", "real"], [], id="link-outside-hidden"),
        pytest.param({}, ["real"], [], id="no-links"),
    ],
)
def test_linked_hidden_paths_finds_each_link_that_would_leak(
    tmp_path: Path, links: dict[str, tuple[bytes, str]], hidden: list[str], linked: list[str]
) -> None:
    """The strip matches names, so a link at, above or inside a hidden path would leave its target visible."""
    assert linked_hidden_paths(_linked_tree(tmp_path / "tree.tgz", links), hidden) == linked


def test_case_insensitive_reports_what_the_disk_does(tmp_path: Path) -> None:
    """The probe agrees with a real lookup under another case, and leaves no file behind."""
    (tmp_path / "probe.txt").write_text("x")
    expected = (tmp_path / "PROBE.TXT").exists()

    assert case_insensitive(tmp_path) is expected
    assert [path.name for path in tmp_path.iterdir()] == ["probe.txt"]


@pytest.mark.parametrize(("ignore_case", "kept"), [(True, set()), (False, {"Secret.txt", "Eval/score.py"})])
def test_strip_archive_drops_case_variants_only_on_a_disk_that_ignores_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool, kept: set[str]
) -> None:
    """On macOS, ``Secret.txt`` opens as ``secret.txt``, so the strip drops it there (SKY-446)."""
    monkeypatch.setattr(repo_tree, "case_insensitive", lambda directory: ignore_case)
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        for name in ("Secret.txt", "Eval/score.py", "src/app.py"):
            info = tarfile.TarInfo(name)
            info.size = 1
            packed.addfile(info, io.BytesIO(b"x"))

    with tarfile.open(strip_archive(archive, ["secret.txt", "eval"], tmp_path / "agent.tgz")) as packed:
        names = set(packed.getnames())

    assert names == {"src/app.py", *kept}


@pytest.mark.parametrize(("ignore_case", "linked"), [(True, ["scoring"]), (False, [])])
def test_linked_hidden_paths_matches_case_variants_only_on_a_disk_that_ignores_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool, linked: list[str]
) -> None:
    """A link named ``Scoring`` is the hidden ``scoring`` on a disk that ignores case."""
    monkeypatch.setattr(repo_tree, "case_insensitive", lambda directory: ignore_case)
    archive = _linked_tree(tmp_path / "tree.tgz", {"Scoring": (tarfile.SYMTYPE, "real")})

    assert linked_hidden_paths(archive, ["scoring"]) == linked


@pytest.mark.parametrize("ignore_case", [True, False])
@pytest.mark.parametrize(("hidden_form", "file_form"), [("NFC", "NFD"), ("NFD", "NFC")])
def test_strip_archive_drops_a_name_in_another_unicode_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool, hidden_form: str, file_form: str
) -> None:
    """macOS opens ``café`` in NFC and NFD form as one file, so the strip drops both forms (SKY-446)."""
    monkeypatch.setattr(repo_tree, "case_insensitive", lambda directory: ignore_case)
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        for name in (unicodedata.normalize(file_form, "eval/café.py"), "src/app.py"):
            info = tarfile.TarInfo(name)
            info.size = 1
            packed.addfile(info, io.BytesIO(b"x"))

    hidden = [unicodedata.normalize(hidden_form, "eval/café.py")]
    with tarfile.open(strip_archive(archive, hidden, tmp_path / "agent.tgz")) as packed:
        names = packed.getnames()

    assert names == ["src/app.py"]


@pytest.mark.parametrize(("hidden_form", "link_form"), [("NFC", "NFD"), ("NFD", "NFC")])
def test_linked_hidden_paths_matches_a_link_in_another_unicode_form(
    tmp_path: Path, hidden_form: str, link_form: str
) -> None:
    """A link named ``café`` in one form is the hidden ``café`` in the other form."""
    archive = _linked_tree(tmp_path / "tree.tgz", {unicodedata.normalize(link_form, "café"): (tarfile.SYMTYPE, "real")})
    hidden = unicodedata.normalize(hidden_form, "café")

    assert linked_hidden_paths(archive, [hidden]) == [hidden]


def test_drop_paths_removes_the_sections_that_touch_a_hidden_path() -> None:
    """A version's edit to a metric file is ignored; its other edits stay."""
    patch = (
        "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        "diff --git a/eval/scorer.py b/eval/scorer.py\n--- a/eval/scorer.py\n+++ b/eval/scorer.py\n"
        "@@ -1 +1 @@\n-a\n+b\n"
    )

    kept = drop_paths(patch, ["eval/scorer.py"])

    assert patch_paths(kept) == ["src/app.py"]
    assert drop_paths(patch, []) == patch
    assert drop_paths("", ["eval"]) == ""


def test_drop_paths_drops_the_whole_patch_when_it_deletes_a_hidden_file(tmp_path: Path) -> None:
    """A moved metric file is a delete plus a new visible file, so nothing of the patch survives (SKY-906)."""
    checkout = _unpacked(tmp_path, {"src/a.py": "x = 1\n", "eval/scorer.py": "secret\n"})
    (checkout / "eval/scorer.py").rename(checkout / "copied.py")
    (checkout / "src/a.py").write_text("x = 2\n")

    patch = version_patch(checkout)

    assert patch_paths(patch) == ["copied.py", "eval/scorer.py", "src/a.py"]
    assert drop_paths(patch, ["eval"]) == ""


@pytest.mark.parametrize(
    ("setting", "value"),
    [("diff.mnemonicPrefix", "true"), ("diff.noprefix", "true"), ("diff.srcPrefix", "z/")],
)
def test_git_config_in_the_checkout_cannot_change_the_patch_headers(tmp_path: Path, setting: str, value: str) -> None:
    """The agent controls its checkout's git config, so a version always keeps ``a/``/``b/`` headers (SKY-353)."""
    checkout = _unpacked(tmp_path, {"src/a.py": "x = 1\n", "eval/scorer.py": "a\n"})
    subprocess.run(["git", "config", setting, value], cwd=checkout, check=True)
    (checkout / "eval/scorer.py").write_text("b\n")

    patch = version_patch(checkout)

    assert patch.startswith("diff --git a/eval/scorer.py b/eval/scorer.py\n")
    assert drop_paths(patch, ["eval/scorer.py"]) == ""


_HUNK = "@@ -1 +1 @@\n-a\n+b\n"


@pytest.mark.parametrize(
    "patch",
    [
        "diff --git c/eval/scorer.py i/eval/scorer.py\n--- c/eval/scorer.py\n+++ i/eval/scorer.py\n" + _HUNK,
        "diff --git a/src/a.py b/src/a.py\n--- c/eval/scorer.py\n+++ i/eval/scorer.py\n" + _HUNK,
        "--- a/eval/scorer.py\n+++ b/eval/scorer.py\n" + _HUNK,
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        "--- a/eval/scorer.py\n+++ b/eval/scorer.py\n" + _HUNK,
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1,2 +1,2 @@\n-x = 1\n?junk\n",
    ],
    ids=["other-prefixes", "other-file-lines", "no-git-header", "after-a-hunk", "corrupt-hunk"],
)
def test_a_header_that_cannot_be_read_is_refused(patch: str) -> None:
    """``git apply`` would apply these, so a file header Skynet cannot read stops the version."""
    kept = drop_paths(patch, ["eval/scorer.py"])

    assert any("cannot read" in problem for problem in patch_violations(kept, ["."]))


def test_header_like_lines_inside_a_hunk_are_allowed() -> None:
    """A removed ``-- a/x`` line and an added ``++ b/x`` line look like headers but belong to the hunk."""
    patch = (
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"
        "@@ -1,2 +1,2 @@\n--- a/x\n+++ b/x\n \n\\ No newline at end of file\n"
    )

    assert patch_violations(patch, ["src"]) == []


@pytest.mark.parametrize("breaker", ["\f", "\u2028", "\r"], ids=["form-feed", "line-separator", "lone-cr"])
def test_a_line_break_python_knows_but_git_does_not_stays_inside_its_hunk_line(breaker: str) -> None:
    """``git apply`` splits only on ``\\n``, so other line breaks must not shift the hunk count (SKY-353)."""
    patch = (
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"
        f"@@ -1,3 +1,3 @@\n-x = 1\n+x = 'A{breaker}B'\n y = 2\n-z = 3\n+++ b/eval/scorer.py\n"
    )

    assert patch_paths(patch) == ["src/a.py"]
    assert patch_violations(patch, ["src"]) == []


def test_apply_patch_runs_no_filter_from_a_bare_repository_layout(
    planted_bare_repo: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tree folder shaped as a bare repository gives ``git apply`` no config (SKY-812).

    Without ``SAFE_GIT`` the same call runs the planted filter, so the plant is live.

    Args:
        planted_bare_repo: Fixture.
        monkeypatch: Pytest fixture.
    """
    repo, marker = planted_bare_repo
    patch = "diff --git a/y b/y\nnew file mode 100644\n--- /dev/null\n+++ b/y\n@@ -0,0 +1 @@\n+hi\n"
    repo_tree.apply_patch(repo, patch)
    assert (repo / "y").read_text() == "hi\n"
    assert not marker.exists()

    (repo / "y").unlink()
    monkeypatch.setattr(repo_tree, "SAFE_GIT", ())
    repo_tree.apply_patch(repo, patch)
    assert marker.exists()


def test_git_refuses_a_bare_repository_layout(
    planted_bare_repo: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``repo_tree._git`` does not treat a bare-repository layout as a repository (SKY-812).

    Args:
        planted_bare_repo: Fixture.
        monkeypatch: Pytest fixture.
    """
    repo, _ = planted_bare_repo
    with pytest.raises(RuntimeError, match=r"safe\.bareRepository"):
        repo_tree._git(["rev-parse", "--git-dir"], repo)
    monkeypatch.setattr(repo_tree, "SAFE_GIT", ())
    assert repo_tree._git(["rev-parse", "--git-dir"], repo).strip() == "."


def test_forget_file_stats_shows_a_same_size_edit_that_keeps_its_mtime(tmp_path: Path) -> None:
    """Show an edit that git's cached stat hides once the index is reloaded (SKY-843).

    On Linux the scorer's checkout reuses the inode and the second of the ctime, so
    the cached stat matches. Telling git to ignore inode and ctime does the same on
    every OS.
    """
    checkout = _unpacked(tmp_path, {"src/app.py": "value = 1\n"})
    for key, value in (("core.checkStat", "minimal"), ("core.trustctime", "false")):
        subprocess.run([*_GIT, "-C", str(checkout), "config", key, value], check=True)
    target = checkout / "src" / "app.py"
    # An mtime older than the index keeps git from rehashing a "racily clean" file.
    os.utime(target, (1_000_000_000, 1_000_000_000))
    subprocess.run([*_GIT, "-C", str(checkout), "update-index", "--refresh"], check=True)
    target.write_text("value = 2\n")
    os.utime(target, (1_000_000_000, 1_000_000_000))

    assert version_patch(checkout) == ""
    forget_file_stats(checkout)
    assert patch_paths(version_patch(checkout)) == ["src/app.py"]


def test_each_form_that_a_disk_reads_as_git_is_a_git_name() -> None:
    """Follow git's own protectNTFS and protectHFS, and leave a normal name alone."""
    bad = [".git", ".GIT", ".git.", ".git . .", ".Git ", "git~1", "GIT~1", "git~1.", ".g\u200cit", "\ufeff.git"]
    bad += [".git\\config", ".git:stream", ".git::$INDEX_ALLOCATION"]
    assert [name for name in bad if not is_git_name(name)] == []
    good = [".gitignore", ".gitattributes", ".github", "git", "git~10", ".git2", "x.git", ".gi t", "digit~1"]
    assert [name for name in good if is_git_name(name)] == []


@pytest.mark.parametrize("on_windows", [False, True], ids=["unix", "windows"])
@pytest.mark.parametrize(
    "entries",
    [
        *([(name, None)] for name in _GIT_CONFIGS),
        [("x", ".git"), ("x/config", None)],
        [("x", ".GIT"), ("x/config", None)],
        [("d/x", ".."), ("d/x/.git/config", None)],
        [("x", ".git/config"), ("x", None)],
    ],
    ids=ascii,
)
def test_no_archive_writes_git_config_or_runs_a_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: list[tuple[str, str | None]], on_windows: bool
) -> None:
    """Stop a tree that carries a git config, before git reads it and runs its command (SKY-1466).

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Pytest monkeypatch.
        entries: The archive entries after ``.gitattributes``: a name, and a link target or ``None`` for the config.
        on_windows: Whether the Windows branch runs.
    """
    if repo_tree._WINDOWS and not on_windows:
        pytest.skip("the disk is a Windows disk")
    monkeypatch.setattr(repo_tree, "_WINDOWS", on_windows)
    marker = tmp_path / "ran"
    config = f'[filter "pwn"]\n\tclean = "touch \'{marker.as_posix()}\'; cat"\n'.encode()
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tree:
        for name, target in [(".gitattributes", None), *entries, ("a.txt", None)]:
            member = tarfile.TarInfo(f"./{name}")
            if target is not None:
                member.type, member.linkname = tarfile.SYMTYPE, target
                tree.addfile(member)
                continue
            data = {".gitattributes": b"* filter=pwn\n", "a.txt": b"a"}.get(name, config)
            member.size = len(data)
            tree.addfile(member, io.BytesIO(data))
    chunk = tmp_path / "chunk"
    chunk.write_text(base64.b64encode(packed.getvalue()).decode("ascii"))
    checkout = tmp_path / "checkout"
    # In the simulated case a link is not made, so the config of a link case is a plain file that git never reads.
    if on_windows and any(target for _name, target in entries) and "/.git/" not in entries[-1][0]:
        with contextlib.suppress(RuntimeError, OSError):
            unpack_tree([chunk], checkout)
    else:
        with pytest.raises(RuntimeError, match=r"git's own files|Windows cannot hold"):
            unpack_tree([chunk], checkout)
    assert not marker.exists()
    written = [path for path in checkout.rglob("*") if path.is_file() and b"pwn" in path.read_bytes()]
    assert [path.relative_to(checkout).parts[0] for path in written if path.name == "config"] in ([], ["x"])


def test_a_hard_link_to_a_git_file_is_refused(tmp_path: Path) -> None:
    """Refuse a second name for git's config, which a later entry could fill.

    Args:
        tmp_path: Scratch folder.
    """
    member = tarfile.TarInfo("x")
    member.type, member.linkname = tarfile.LNKTYPE, ".GIT/config"
    with pytest.raises(RuntimeError, match="git's own files"):
        repo_tree.check_member(member, str(tmp_path))


def test_a_repository_with_normal_git_text_files_still_unpacks(tmp_path: Path) -> None:
    """Keep the files whose names only start like ``.git``."""
    files = {
        ".gitignore": "x\n",
        ".gitattributes": "* text\n",
        ".github/workflows/ci.yml": "on: push\n",
        "a.git/b": "b\n",
    }
    checkout = _unpacked(tmp_path, files)
    assert {name: (checkout / name).read_text() for name in files} == files
    assert version_patch(checkout) == ""
