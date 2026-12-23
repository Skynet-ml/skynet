"""Tests for the repository browser's opening look (size gate, README + manifest preload) and local folders."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ...api.errors import DomainError
from ...config import settings
from ...connectors import repo_drafts
from ...connectors.github_repo import RepoFetchError
from ...local.folder_tree import folder_entries, folder_source_id
from ...local.tests.test_folder_tree import SHARED_VECTOR_ID
from ...models.blackbox import LOCAL_REPO_PROVIDER
from ..agents import repo_browser
from ..agents.repo_browser import (
    KEY_FILE_BYTES,
    FolderReadRefusedError,
    LocalFolderBrowser,
    RepoBrowser,
    RepoCheckoutError,
    checkout_commit,
    checkout_fetcher,
    checkout_tarball,
    fetch_repo_tarball,
    read_folder_text,
)
from ..agents.speculative_calls import EarlyCalls


def _browser(paths: list[str]) -> RepoBrowser:
    """Build a browser over a flat list of file paths."""
    return RepoBrowser(
        token="t",
        repository="acme/shop",
        branch="main",
        editable_paths=["."],
        entries=[{"path": p, "type": "file"} for p in paths],
        truncated=False,
    )


def test_preload_reads_only_root_readme_and_manifest(monkeypatch) -> None:
    """One README and one manifest at the root are read, capped, and land in the summary."""
    reads: list[tuple[str, int]] = []

    def fake_read(_token: str, _repo: str, _branch: str, path: str, max_bytes: int) -> tuple[str, bool]:
        """Record the read and return short text; the manifest comes back cut."""
        reads.append((path, max_bytes))
        return f"contents of {path}", path == "package.json"

    monkeypatch.setattr(repo_browser.github, "read_text_file", fake_read)
    browser = _browser(["README.md", "package.json", "pyproject.toml", "docs/README.md", "src/app.ts"])
    browser.preload_key_files()

    assert reads == [("README.md", KEY_FILE_BYTES), ("package.json", KEY_FILE_BYTES)]
    summary = browser.summary()
    lines = summary.splitlines()
    assert "--- README.md (already read for you) ---" in lines
    assert lines[lines.index("--- README.md (already read for you) ---") + 1] == "contents of README.md"
    assert "contents of package.json\n... (file cut here)" in summary


def test_preload_skips_unreadable_and_missing_files(monkeypatch) -> None:
    """A failing read is skipped, and a repository without key files reads nothing."""

    def failing_read(*_args: Any) -> tuple[str, bool]:
        """Fail like GitHub would on a lost connection."""
        raise RuntimeError("boom")

    monkeypatch.setattr(repo_browser.github, "read_text_file", failing_read)
    browser = _browser(["readme.rst"])
    browser.preload_key_files()
    assert "already read for you" not in browser.summary()

    _browser(["src/main.go"]).preload_key_files()


def test_reads_flag_failures_and_the_empty_folder_by_key(monkeypatch) -> None:
    """A failed read returns ``{"error": ...}`` and an empty folder ``{"note": ...}``; the chat card reads the key."""

    def broken(*_args: Any) -> tuple[str, bool]:
        """Fail like a host read error."""
        raise RuntimeError("502 Bad Gateway")

    monkeypatch.setattr(repo_browser.github, "read_text_file", broken)
    browser = RepoBrowser(
        token="t",
        repository="acme/shop",
        branch="main",
        editable_paths=["."],
        entries=[{"path": "empty", "type": "dir"}, {"path": "src/app.ts", "type": "file"}],
        truncated=False,
    )

    assert browser.list_repo_folder("empty") == {"note": "The folder is empty."}
    assert browser.list_repo_folder("missing") == {"error": "No folder named 'missing' in the repository."}
    assert browser.read_repo_file("missing.py") == {
        "error": "No file named 'missing.py' in the repository. Check the tree for the exact path."
    }
    assert browser.read_repo_file("src/app.ts") == {"error": "Could not read it: 502 Bad Gateway"}
    assert isinstance(browser.list_repo_folder("src"), str)
    browser._reads = repo_browser.READS_PER_TURN
    assert browser.read_repo_file("src/app.ts") == {
        "error": "Read limit for this turn reached. Work with what you have read, or ask the user."
    }


def test_summary_tree_lines_are_pinned() -> None:
    """The chat card's ``repoTree`` finds the tree by these exact lines, so a change here must update it too."""
    browser = RepoBrowser(
        token="t",
        repository="acme/shop",
        branch="main",
        editable_paths=["."],
        entries=[{"path": "a.py", "type": "file"}],
        truncated=True,
    )
    lines = browser.summary().splitlines()

    assert "Tree ([editable] marks what the optimizer may change):" in lines
    assert "GitHub cut the tree short, so some files are missing above." in lines


def test_summary_without_editable_paths_points_to_the_repository_screen() -> None:
    """The setup agent gets no editable paths, so the summary must not claim the whole repository may change."""
    summary = _with_editable([]).summary()

    assert "The Repository screen sets the paths the optimizer may change." in summary.splitlines()
    assert "whole repository" not in summary
    assert "The optimizer may change: src." in _with_editable(["src"]).summary().splitlines()


def _with_editable(paths: list[str]) -> RepoBrowser:
    """Build a one-file browser with the given editable paths.

    Args:
        paths: The editable paths.

    Returns:
        The browser.
    """
    return RepoBrowser(
        token="t",
        repository="acme/shop",
        branch="main",
        editable_paths=paths,
        entries=[{"path": "a.py", "type": "file"}],
        truncated=False,
    )


def test_a_repeat_read_in_one_turn_returns_a_note_and_uses_no_read(monkeypatch) -> None:
    """A second read of the same file returns a short note, does not read the host, and uses no read (SKY-796)."""
    reads: list[str] = []

    def fake_read(_token: str, _repo: str, _branch: str, path: str, _max_bytes: int) -> tuple[str, bool]:
        """Record the read and return one line."""
        reads.append(path)
        return f"contents of {path}", False

    monkeypatch.setattr(repo_browser.github, "read_text_file", fake_read)
    browser = _browser(["evaluation/README.md", "src/app.py"])

    assert browser.read_repo_file("evaluation/README.md") == "   1 contents of evaluation/README.md"
    spent = browser._reads
    repeat = browser.read_repo_file("/evaluation/README.md ")
    assert repeat == {"note": "evaluation/README.md was already read in this turn. Use the text from that read."}
    assert browser._reads == spent
    assert reads == ["evaluation/README.md"]

    browser._reads = repo_browser.READS_PER_TURN
    assert browser.read_repo_file("evaluation/README.md") == repeat
    assert browser.read_repo_file("src/app.py") == {
        "error": "Read limit for this turn reached. Work with what you have read, or ask the user."
    }
    assert browser.files_read == ["evaluation/README.md"]


async def test_an_early_read_counts_only_when_a_real_call_uses_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unused early read uses no read and is not marked as read; a used one counts once, with the note after it.

    Args:
        monkeypatch: Replaces the host read.
    """
    browser, caps = _reading(monkeypatch, "text")

    async def run(_name: str, args: dict[str, Any]) -> Any:
        """Read a file as the tool does.

        Args:
            _name: The tool.
            args: Its arguments.

        Returns:
            The tool's value.
        """
        return browser.read_repo_file(**args)

    args = {"path": "big.py"}
    calls = EarlyCalls(run, ["read_repo_file"])
    unused = calls.guess("reply", "read_repo_file", args)
    assert unused is not None
    await calls.value(unused)
    calls.clear()
    assert (browser._reads, browser.files_read) == (0, [])
    calls.guess("reply", "read_repo_file", args)
    first = await calls.run("reply", "read_repo_file", args, lambda: run("", args))
    assert first == "   1 text"
    assert (browser._reads, browser.files_read, len(caps)) == (1, ["big.py"], 2)
    calls.guess("reply", "read_repo_file", args)
    again = await calls.run("reply", "read_repo_file", args, lambda: run("", args))
    assert "already read" in again["note"]
    assert browser._reads == 1


def _reading(monkeypatch: pytest.MonkeyPatch, text: str, truncated: bool = False) -> tuple[RepoBrowser, list[int]]:
    """Build a browser over one file ``big.py`` whose host read returns a fixed text.

    Args:
        monkeypatch: The test's monkeypatch.
        text: The text the host returns.
        truncated: Whether the host says the byte cap cut the text.

    Returns:
        The browser, and the byte cap of each host read.
    """
    caps: list[int] = []

    def fake_read(_token: str, _repo: str, _branch: str, _path: str, max_bytes: int) -> tuple[str, bool]:
        """Record the byte cap and return the text."""
        caps.append(max_bytes)
        return text, truncated

    monkeypatch.setattr(repo_browser.github, "read_text_file", fake_read)
    return _browser(["big.py"]), caps


def test_a_long_file_is_read_in_parts_by_start_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each part holds FILE_LINES lines with their real numbers, and its cut note names the next start line."""
    browser, caps = _reading(monkeypatch, "\n".join(f"line {n}" for n in range(1, 902)) + "\n")

    first = browser.read_repo_file("big.py")
    second = browser.read_repo_file("big.py", start_line=401)
    third = browser.read_repo_file("big.py", start_line=801)

    assert isinstance(first, str)
    assert isinstance(second, str)
    assert isinstance(third, str)
    assert first.splitlines()[0] == "   1 line 1"
    assert first.splitlines()[-2:] == [
        " 400 line 400",
        "... (file cut here; lines 1-400 came back; call read_repo_file with start_line=401 for the next part)",
    ]
    assert second.splitlines()[0] == " 401 line 401"
    assert second.splitlines()[-2:] == [
        " 800 line 800",
        "... (file cut here; lines 401-800 came back; call read_repo_file with start_line=801 for the next part)",
    ]
    assert third.splitlines() == [f"{n:>4} line {n}" for n in range(801, 902)]
    assert caps == [repo_browser.FILE_SCAN_BYTES] * 3
    assert browser._reads == 3
    assert browser.files_read == ["big.py"]


def test_a_read_takes_lines_401_to_800_of_a_1000_line_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """``start_line`` and ``limit`` pick one part; ``limit`` never goes past FILE_LINES, and the note names the rest."""
    browser, _caps = _reading(monkeypatch, "\n".join(f"line {n}" for n in range(1, 1001)) + "\n")

    part = browser.read_repo_file("big.py", start_line=401, limit=10_000)
    assert isinstance(part, str)
    assert part.splitlines()[0] == " 401 line 401"
    assert part.splitlines()[-2:] == [
        " 800 line 800",
        "... (file cut here; lines 401-800 came back; call read_repo_file with start_line=801 for the next part)",
    ]
    short = browser.read_repo_file("big.py", start_line=401, limit=2)
    assert short == (
        " 401 line 401\n 402 line 402\n"
        "... (file cut here; lines 401-402 came back; call read_repo_file with start_line=403 for the next part)"
    )
    # Another limit is another part, so it is a read; the same start and limit again is a repeat.
    assert browser._reads == 2
    assert browser.read_repo_file("big.py", start_line=401, limit=2) == {
        "note": "big.py from line 401 was already read in this turn. Use the text from that read."
    }
    assert browser.read_repo_file("big.py", start_line=999, limit=0) == (
        " 999 line 999\n"
        "... (file cut here; lines 999-999 came back; call read_repo_file with start_line=1000 for the next part)"
    )


def test_a_repeat_of_a_part_is_a_note_and_a_new_part_is_a_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The repeat guard is per part: the same start line returns a note, another start line reads (SKY-796)."""
    browser, caps = _reading(monkeypatch, "\n".join(f"line {n}" for n in range(1, 502)))

    browser.read_repo_file("big.py", start_line=401)
    assert browser.read_repo_file("big.py", start_line=401) == {
        "note": "big.py from line 401 was already read in this turn. Use the text from that read."
    }
    assert browser._reads == 1
    # A start line below 1 is the top of the file, so it shares the first part's guard.
    assert str(browser.read_repo_file("big.py", start_line=0)).startswith("   1 line 1\n")
    assert browser.read_repo_file("big.py") == {
        "note": "big.py was already read in this turn. Use the text from that read."
    }
    assert len(caps) == 2


def test_a_start_line_past_the_end_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start line after the last line returns the line count, and the failed part is not a repeat."""
    browser, _caps = _reading(monkeypatch, "a\nb\nc\n")

    assert browser.read_repo_file("big.py", start_line=4) == {"error": "big.py has only 3 lines."}
    assert browser.read_repo_file("big.py", start_line=4) == {"error": "big.py has only 3 lines."}
    assert browser.read_repo_file("big.py", start_line=3) == "   3 c"
    assert browser.files_read == ["big.py"]


def test_a_part_stops_at_the_byte_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A part holds at most FILE_BYTES bytes, and one line longer than that comes back cut and marked."""
    wide = "x" * 1_000
    browser, _caps = _reading(monkeypatch, "\n".join([wide] * 100 + ["y" * (repo_browser.FILE_BYTES + 5), "end"]))

    first = browser.read_repo_file("big.py")
    assert isinstance(first, str)
    # 39 lines of 1,000 bytes and their line ends fit in 40,000 bytes; the 40th does not.
    assert first.splitlines()[-2:] == [
        f"  39 {wide}",
        "... (file cut here; lines 1-39 came back; call read_repo_file with start_line=40 for the next part)",
    ]
    long_line = browser.read_repo_file("big.py", start_line=101)
    assert long_line == (
        f" 101 {'y' * repo_browser.FILE_BYTES} ... (line cut here; the rest of this line cannot be read)\n"
        "... (file cut here; lines 101-101 came back; call read_repo_file with start_line=102 for the next part)"
    )
    assert browser.read_repo_file("big.py", start_line=102) == " 102 end"


def test_a_part_counts_bytes_not_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    """Text of three-byte characters fills a part three times faster, so a part never grows past FILE_BYTES bytes."""
    wide = "\u4e2d" * 1_000
    browser, _caps = _reading(monkeypatch, "\n".join([wide] * 20 + ["\u4e2d" * repo_browser.FILE_BYTES]))

    first = browser.read_repo_file("big.py")
    assert isinstance(first, str)
    assert (
        first.splitlines()[-1]
        == "... (file cut here; lines 1-13 came back; call read_repo_file with start_line=14 for the next part)"
    )
    long_line = browser.read_repo_file("big.py", start_line=21)
    assert isinstance(long_line, str)
    # 40,000 bytes hold 13,333 whole characters; the cut drops the third of a character that is left.
    assert long_line == f"  21 {chr(0x4E2D) * 13_333} ... (line cut here; the rest of this line cannot be read)"


def test_the_parts_stop_at_the_scan_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """When the host cuts the file at the byte cap, the half last line is dropped and the note says the parts end."""
    browser, _caps = _reading(monkeypatch, "one\ntwo\nthr", truncated=True)

    assert browser.read_repo_file("big.py") == (
        "   1 one\n   2 two\n... (file cut here; lines 1-2 came back; the rest is past the read size limit)"
    )
    assert browser.read_repo_file("big.py", start_line=3) == {
        "error": f"Line 3 of big.py is past the read size limit of {repo_browser.FILE_SCAN_BYTES} bytes."
    }


def test_line_numbers_match_an_editor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a line feed ends a line, a CRLF file loses its carriage returns, and a one-line file reads "1 line"."""
    browser, _caps = _reading(monkeypatch, "a\fb\r\nc\u2028d\r\n")

    assert browser.read_repo_file("big.py") == "   1 a\fb\n   2 c\u2028d"
    assert browser.read_repo_file("big.py", start_line=3) == {"error": "big.py has only 2 lines."}
    one, _caps = _reading(monkeypatch, "a\n")
    assert one.read_repo_file("big.py", start_line=2) == {"error": "big.py has only 1 line."}


def test_a_cut_inside_a_crlf_line_end_keeps_the_last_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """A byte cap between the carriage return and the line feed leaves a whole last line, so the part keeps it."""
    browser, _caps = _reading(monkeypatch, "one\r\ntwo\r", truncated=True)

    assert browser.read_repo_file("big.py") == (
        "   1 one\n   2 two\n... (file cut here; lines 1-2 came back; the rest is past the read size limit)"
    )


def test_a_cut_inside_a_very_long_line_still_shows_its_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """A half last line longer than a part comes back cut and marked, so a huge line after a short one is readable."""
    browser, _caps = _reading(monkeypatch, "a\n" + "x" * (repo_browser.FILE_BYTES + 5), truncated=True)

    assert browser.read_repo_file("big.py") == (
        "   1 a\n... (file cut here; lines 1-1 came back; call read_repo_file with start_line=2 for the next part)"
    )
    assert browser.read_repo_file("big.py", start_line=2) == (
        f"   2 {'x' * repo_browser.FILE_BYTES} ... (line cut here; the rest of this line cannot be read)\n"
        "... (file cut here; lines 2-2 came back; the rest is past the read size limit)"
    )


def test_a_cut_at_a_line_end_keeps_the_last_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """A byte cap that falls right after a line end leaves a whole last line, so the part keeps it."""
    browser, _caps = _reading(monkeypatch, "one\ntwo\n", truncated=True)

    assert browser.read_repo_file("big.py") == (
        "   1 one\n   2 two\n... (file cut here; lines 1-2 came back; the rest is past the read size limit)"
    )


@pytest.mark.usefixtures("local_mode")
def test_a_local_folder_file_is_read_in_parts(tmp_path: Path) -> None:
    """The local browser reads a long file from disk in parts, like a host file."""
    root = _folder(tmp_path, {"big.py": "".join(f"line {n}\n" for n in range(1, 451))})
    browser = LocalFolderBrowser(root)

    first = browser.read_repo_file("big.py")
    assert isinstance(first, str)
    assert first.endswith(
        " 400 line 400\n... (file cut here; lines 1-400 came back; call read_repo_file with start_line=401 for the next part)"
    )
    assert browser.read_repo_file("big.py", start_line=401) == "\n".join(f" {n} line {n}" for n in range(401, 451))


async def _early_local_read(
    root: Path, change: Callable[[], None], path: str = "a.txt"
) -> tuple[Any, LocalFolderBrowser, EarlyCalls]:
    """Read a file early, change the folder with no sign in the turn, then make the real call.

    Args:
        root: The folder.
        change: Changes the folder between the early read and its use.
        path: The file; it holds ``old``.

    Returns:
        What the model reads, the folder browser and the turn's early calls.
    """
    browser = LocalFolderBrowser(root)

    async def run(_name: str, args: dict[str, Any]) -> Any:
        """Read a file as the tool does.

        Args:
            _name: The tool.
            args: Its arguments.

        Returns:
            The tool's value.
        """
        return browser.read_repo_file(**args)

    args = {"path": path}
    calls = EarlyCalls(run, ["read_repo_file"])
    guess = calls.guess("reply", "read_repo_file", args)
    assert guess is not None
    assert await calls.value(guess) == "   1 old"
    change()
    return await calls.run("reply", "read_repo_file", args, lambda: run("", args)), browser, calls


def _late_writer(release: Path, target: Path) -> subprocess.Popen[bytes]:
    """Start a command that writes a file only after its call returned.

    Args:
        release: The command waits until this file is there.
        target: The file that it writes.

    Returns:
        The command.
    """
    script = 'while [ ! -e "$1" ]; do sleep 0.02; done; printf "new text\\n" > "$2"'
    return subprocess.Popen(["/bin/sh", "-c", script, "sh", str(release), str(target)])


@pytest.mark.usefixtures("local_mode")
async def test_an_early_read_is_not_used_after_a_command_that_outlives_its_call_writes(tmp_path: Path) -> None:
    """A command writes the file after its call returned; the model reads the new text, and the read counts once.

    Args:
        tmp_path: The folder.
    """
    root = _folder(tmp_path, {"a.txt": "old\n"})
    release = tmp_path.with_name(f"{tmp_path.name}-go")
    command = _late_writer(release, root / "a.txt")

    def finish() -> None:
        """Let the command write, and wait for its end."""
        release.touch()
        assert command.wait(timeout=30) == 0

    try:
        value, browser, calls = await _early_local_read(root, finish)
    finally:
        command.kill()
        command.wait()
    assert value == "   1 new text"
    assert (browser._reads, browser.files_read) == (1, ["a.txt"])
    assert (calls.hits, calls.wasted) == (0, 1)


def _edit_and_put_the_time_back(path: Path) -> None:
    """Write a text of the same size and restore the modified time, as some tools do.

    Args:
        path: The file.
    """
    before = path.stat()
    path.write_text("new\n", encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def _replace_by_rename(path: Path) -> None:
    """Replace the file as an editor does on save.

    Args:
        path: The file.
    """
    fresh = path.with_name("a.tmp")
    fresh.write_text("new\n", encoding="utf-8")
    fresh.replace(path)


@pytest.mark.usefixtures("local_mode")
@pytest.mark.parametrize("change", [_edit_and_put_the_time_back, _replace_by_rename])
async def test_an_early_read_is_not_used_after_another_writer(tmp_path: Path, change: Callable[[Path], None]) -> None:
    """The user or another chat changes the file; the same size or modified time does not hide it.

    Args:
        tmp_path: The folder.
        change: The other writer.
    """
    root = _folder(tmp_path, {"a.txt": "old\n"})
    value, browser, _ = await _early_local_read(root, lambda: change(root / "a.txt"))
    assert value == "   1 new"
    assert browser._reads == 1


@pytest.mark.usefixtures("local_mode")
async def test_an_early_read_is_not_used_after_its_folder_became_a_link(tmp_path: Path) -> None:
    """The file keeps its inode, size and times when its folder moves away, but the read never follows the link.

    Args:
        tmp_path: Holds the folder, and the place outside it.
    """
    root = _folder(tmp_path / "project", {"src/a.txt": "old\n"})

    def move() -> None:
        """Move the parent folder out and put a link to it in its place."""
        (root / "src").rename(tmp_path / "moved")
        (root / "src").symlink_to(tmp_path / "moved", target_is_directory=True)

    value, browser, calls = await _early_local_read(root, move, "src/a.txt")
    assert "goes through a link" in value["error"]
    assert (browser._reads, calls.hits) == (1, 0)


@pytest.mark.usefixtures("local_mode")
async def test_an_early_read_of_an_unchanged_file_is_used(tmp_path: Path) -> None:
    """A change of another file does not end the early read.

    Args:
        tmp_path: The folder.
    """
    root = _folder(tmp_path, {"a.txt": "old\n", "b.txt": "old\n"})
    value, browser, calls = await _early_local_read(root, (root / "b.txt").unlink)
    assert value == "   1 old"
    assert (browser._reads, calls.hits, calls.wasted) == (1, 1, 0)


def test_a_failed_or_hidden_read_is_not_a_repeat(monkeypatch) -> None:
    """A read that failed is tried again, and a file the draft deletes after a read is missing, not a repeat."""
    replies: list[Any] = [RuntimeError("502 Bad Gateway"), ("print(1)", False)]

    def flaky_read(*_args: Any) -> tuple[str, bool]:
        """Fail once like a host read error, then return the file."""
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(repo_browser.github, "read_text_file", flaky_read)
    browser = _browser(["src/app.py"])

    assert browser.read_repo_file("src/app.py") == {"error": "Could not read it: 502 Bad Gateway"}
    assert browser.read_repo_file("src/app.py") == "   1 print(1)"
    browser.hide(["src/app.py"])
    assert browser.read_repo_file("src/app.py") == {
        "error": "No file named 'src/app.py' in the repository. Check the tree for the exact path."
    }


def test_read_unmetered_skips_the_read_limit_and_the_read_list(monkeypatch) -> None:
    """An unmetered read works past the read limit, does not use a read, and returns ``None`` for a missing file."""
    reads: list[tuple[str, int]] = []

    def fake_read(_token: str, _repo: str, _branch: str, path: str, max_bytes: int) -> tuple[str, bool]:
        """Record the read and return short text."""
        reads.append((path, max_bytes))
        return f"contents of {path}", False

    monkeypatch.setattr(repo_browser.github, "read_text_file", fake_read)
    browser = _browser(["ascent.toml"])
    browser._reads = repo_browser.READS_PER_TURN

    assert browser.read_unmetered("ascent.toml", 100) == ("contents of ascent.toml", False)
    assert browser.read_unmetered("missing.toml", 100) is None
    assert reads == [("ascent.toml", 100)]
    assert browser._reads == repo_browser.READS_PER_TURN
    assert browser.files_read == []


def test_read_unmetered_asks_the_host_when_the_tree_is_cut(monkeypatch) -> None:
    """On a cut tree an unlisted file is read from the host: a 404 means no file, another failure raises."""
    answers: dict[str, Exception | tuple[str, bool]] = {
        "ascent.toml": ("contents", False),
        "missing.toml": DomainError("connectors.not_found", status=404, provider="GitHub"),
        "broken.toml": DomainError("connectors.unreachable", status=502, provider="GitHub"),
    }

    def fake_read(_token: str, _repo: str, _branch: str, path: str, _max_bytes: int) -> tuple[str, bool]:
        """Answer like the host would for each path."""
        answer = answers[path]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(repo_browser.github, "read_text_file", fake_read)
    browser = RepoBrowser(
        token="t", repository="acme/shop", branch="main", editable_paths=["."], entries=[], truncated=True
    )

    assert browser.read_unmetered("ascent.toml", 100) == ("contents", False)
    assert browser.read_unmetered("missing.toml", 100) is None
    with pytest.raises(DomainError):
        browser.read_unmetered("broken.toml", 100)


@pytest.fixture
def local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the test as the desktop app does.

    Args:
        monkeypatch: The test's monkeypatch.
    """
    monkeypatch.setattr(settings, "local_mode", True)


def _files(root: Path) -> set[str]:
    """List a folder's files as the browser does, for a direct ``read_folder_text`` call.

    Args:
        root: The folder.

    Returns:
        The file paths from the folder root.
    """
    return {str(e["path"]) for e in folder_entries(root, None)[0] if e.get("type") == "file"}


def _folder(root: Path, files: dict[str, str]) -> Path:
    """Write files under a folder.

    Args:
        root: The folder.
        files: Path from the folder root to text.

    Returns:
        The folder.
    """
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _paths(entries: list[dict[str, Any]]) -> list[str]:
    """Return the entry paths, with a slash after a folder.

    Args:
        entries: Tree entries.

    Returns:
        The paths.
    """
    return [e["path"] + ("/" if e["type"] == "dir" else "") for e in entries]


@pytest.mark.usefixtures("local_mode")
def test_a_local_folder_gives_the_same_tree_and_file_output_as_a_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The local browser lists, reads and summarizes like the GitHub browser over the same files."""
    files = {"README.md": "# Shop\n", "pyproject.toml": "[project]\n", "src/app.py": "x = 1\ny = 2\n"}
    root = _folder(tmp_path, files)

    def fake_read(_token: str, _repo: str, _branch: str, path: str, _max_bytes: int) -> tuple[str, bool]:
        """Return the same text the folder holds."""
        return files[path], False

    monkeypatch.setattr(repo_browser.github, "read_text_file", fake_read)
    local = LocalFolderBrowser(root)
    hosted = RepoBrowser(
        token="t",
        repository="acme/shop",
        branch="main",
        editable_paths=[],
        entries=local._entries,
        truncated=False,
    )

    assert _paths(local._entries) == ["README.md", "pyproject.toml", "src/", "src/app.py"]
    assert local.provider == LOCAL_REPO_PROVIDER
    assert local._token is None
    assert local.read_repo_file("src/app.py") == hosted.read_repo_file("src/app.py") == "   1 x = 1\n   2 y = 2"
    assert local.list_repo_folder("src") == hosted.list_repo_folder("src")
    local.preload_key_files()
    hosted.preload_key_files()
    assert local.summary().splitlines()[1:] == hosted.summary().splitlines()[1:]
    assert local.summary().splitlines()[0] == (
        f"Local folder {root.resolve()}. It has no branch, no pull request and no host link."
    )


@pytest.mark.usefixtures("local_mode")
def test_the_local_tree_skips_git_env_files_and_what_gitignore_ignores(tmp_path: Path) -> None:
    """The tree follows .gitignore (nested files, negation, folder-only rules) and never shows .git or .env*."""
    root = _folder(
        tmp_path,
        {
            ".git/config": "[core]\n",
            ".env": "SECRET=1\n",
            ".env.local": "SECRET=2\n",
            "config/.envrc": "export SECRET=3\n",
            ".gitignore": "*.log\n!keep.log\nbuild/\n/top.txt\n",
            "app.log": "",
            "keep.log": "",
            "top.txt": "",
            "build/out.js": "",
            "src/build": "a file named build stays",
            "src/top.txt": "",
            "src/.gitignore": "secret_*.py\n",
            "src/secret_key.py": "",
            "src/main.py": "",
            "other/secret_key.py": "",
        },
    )

    entries, truncated = folder_entries(root)

    assert not truncated
    assert _paths(entries) == [
        ".gitignore",
        "config/",
        "keep.log",
        "other/",
        "other/secret_key.py",
        "src/",
        "src/.gitignore",
        "src/build",
        "src/main.py",
        "src/top.txt",
    ]


@pytest.mark.usefixtures("local_mode")
def test_the_local_tree_stops_at_the_entry_cap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A folder past the cap shows a cut tree and says so in the summary."""
    monkeypatch.setattr(repo_browser, "FOLDER_ENTRIES_MAX", 2)
    root = _folder(tmp_path, {"a.py": "", "b.py": "", "c.py": ""})

    entries, truncated = folder_entries(root, 2)

    assert (_paths(entries), truncated) == (["a.py", "b.py"], True)
    assert "The folder has more than 2 entries, so some files are missing above." in (
        LocalFolderBrowser(root).summary().splitlines()
    )


@pytest.mark.usefixtures("local_mode")
@pytest.mark.parametrize("path", ["../outside.txt", "src/../../outside.txt", "/etc/passwd", "C:/x.txt", ""])
def test_a_local_read_refuses_a_path_that_leaves_the_folder(tmp_path: Path, path: str) -> None:
    """A ``..`` part, an absolute path or an empty path is refused before any disk read."""
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    root = _folder(tmp_path / "repo", {"src/app.py": "x = 1\n"})

    with pytest.raises(FolderReadRefusedError):
        read_folder_text(root, path, 100, _files(root))


@pytest.mark.usefixtures("local_mode")
def test_a_local_folder_never_follows_a_link(tmp_path: Path) -> None:
    """No link is in the tree, and a read through any link is refused, as the run never copies one."""
    outside = _folder(tmp_path / "outside", {"secret.txt": "outside", "inner/x.txt": "outside"})
    root = _folder(tmp_path / "repo", {"src/app.py": "x = 1\n", "src/inner.py": "y = 1\n"})
    (root / "leak.txt").symlink_to(outside / "secret.txt")
    (root / "leakdir").symlink_to(outside / "inner")
    (root / "srclink").symlink_to(root / "src")
    (root / "alias.py").symlink_to(root / "src" / "inner.py")

    assert _paths(folder_entries(root)[0]) == ["src/", "src/app.py", "src/inner.py"]
    for path in ("leak.txt", "leakdir/x.txt", "srclink/app.py", "alias.py"):
        with pytest.raises(FolderReadRefusedError, match="goes through a link"):
            read_folder_text(root, path, 100, _files(root))
    browser = LocalFolderBrowser(root)
    assert browser.read_repo_file("leak.txt") == {
        "error": "No file named 'leak.txt' in the folder. Check the tree for the exact path."
    }


@pytest.mark.usefixtures("local_mode")
@pytest.mark.parametrize("swap", ["link", "fifo"])
def test_a_file_swapped_after_the_check_is_refused_without_a_hang(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, swap: str
) -> None:
    """A link or pipe put in place of a checked file fails the open, and never leaks or blocks the read."""
    outside = _folder(tmp_path / "outside", {"secret.txt": "outside"})
    root = _folder(tmp_path / "repo", {"app.py": "x = 1\n"})
    checked = repo_browser._folder_file

    def check_then_swap(base: Path, path: str) -> str:
        """Pass the checks, then swap the file on disk before the open."""
        rel = checked(base, path)
        (base / rel).unlink()
        if swap == "link":
            (base / rel).symlink_to(outside / "secret.txt")
        else:
            os.mkfifo(base / rel)
        return rel

    monkeypatch.setattr(repo_browser, "_folder_file", check_then_swap)

    with pytest.raises(OSError):
        read_folder_text(root, "app.py", 100, {"app.py"})


@pytest.mark.usefixtures("local_mode")
def test_a_cut_listing_never_reads_a_file_the_filter_drops(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Past the entry cap, a gitignored file stays unreadable, though the shown tree is cut."""
    monkeypatch.setattr(repo_browser, "FOLDER_ENTRIES_MAX", 2)
    root = _folder(
        tmp_path, {".gitignore": "ascent.toml\n", "ascent.toml": "[run]\n", "a.py": "", "b.py": "", "c.py": ""}
    )

    browser = LocalFolderBrowser(root)

    assert browser._truncated
    assert len(browser._entries) == 2
    assert browser.read_unmetered("ascent.toml", 100) is None
    assert browser.read_unmetered("c.py", 100) == ("", False)
    assert "error" in browser.read_repo_file("ascent.toml")
    with pytest.raises(DomainError):
        read_folder_text(root, "ascent.toml", 100, _files(root))


@pytest.mark.usefixtures("local_mode")
def test_a_folder_over_the_cap_is_walked_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The cut tree is the full listing's prefix, so one walk gives the tree, the cut flag and the id."""
    root = _folder(tmp_path, {"a.py": "", "b.py": "", "c/d.py": "1\n"})
    monkeypatch.setattr(repo_browser, "FOLDER_ENTRIES_MAX", 2)
    cut, _ = folder_entries(root, 2)
    calls: list[int | None] = []

    def counted(base: Path, limit: int | None) -> tuple[list[dict[str, Any]], bool]:
        """Count each walk of the folder."""
        calls.append(limit)
        return folder_entries(base, limit)

    monkeypatch.setattr(repo_browser, "folder_entries", counted)

    browser = LocalFolderBrowser(root)

    assert len(calls) == 1
    assert (browser._entries, browser._truncated) == (cut, True)
    assert browser.branch == folder_source_id(root)
    assert browser._files == {"a.py", "b.py", "c/d.py"}


@pytest.mark.usefixtures("local_mode")
def test_a_local_folder_never_returns_env_file_content(tmp_path: Path) -> None:
    """A ``.env*`` file, a file in a ``.env*`` folder, and a link to one are refused."""
    root = _folder(
        tmp_path, {".env": "SECRET=1\n", ".Env.local": "SECRET=3\n", ".envs/prod.txt": "SECRET=2\n", "app.py": ""}
    )
    (root / "settings.txt").symlink_to(root / ".env")

    assert _paths(folder_entries(root)[0]) == ["app.py"]
    for path in (".env", "./.env", ".Env.local", ".envs/prod.txt"):
        with pytest.raises(FolderReadRefusedError, match=r"\.env file"):
            read_folder_text(root, path, 100, _files(root))
    with pytest.raises(FolderReadRefusedError, match="goes through a link"):
        read_folder_text(root, "settings.txt", 100, _files(root))
    browser = LocalFolderBrowser(root)
    browser.preload_key_files()
    assert "SECRET" not in browser.summary()
    assert "SECRET" not in str(browser.read_repo_file(".env"))


@pytest.mark.usefixtures("local_mode")
def test_a_local_read_of_a_missing_file_is_not_found_and_a_long_file_is_cut(tmp_path: Path) -> None:
    """A missing file raises the hosts' ``connectors.not_found``; a read stops at the limit and says so."""
    root = _folder(tmp_path, {"big.txt": "abcdef"})

    with pytest.raises(DomainError) as missing:
        read_folder_text(root, "none.txt", 100, _files(root))
    assert (missing.value.code, missing.value.status_code) == ("connectors.not_found", 404)
    assert read_folder_text(root, "big.txt", 4, _files(root)) == ("abcd", True)
    assert read_folder_text(root, "big.txt", 6, _files(root)) == ("abcdef", False)


def test_a_local_folder_is_refused_outside_local_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The server never reads a disk folder; only the desktop app does, and only by an absolute path."""
    root = _folder(tmp_path, {"app.py": ""})
    monkeypatch.setattr(settings, "local_mode", False)

    for read in (
        lambda: LocalFolderBrowser(root),
        lambda: read_folder_text(root, "app.py", 9, _files(root)),
    ):
        with pytest.raises(FolderReadRefusedError, match="only in the desktop app"):
            read()
    monkeypatch.setattr(settings, "local_mode", True)
    with pytest.raises(FolderReadRefusedError, match="absolute"):
        LocalFolderBrowser("relative/folder")
    with pytest.raises(FolderReadRefusedError, match="No folder"):
        LocalFolderBrowser(root / "app.py")


@pytest.mark.usefixtures("local_mode")
def test_the_browser_branch_is_the_run_source_id(tmp_path: Path) -> None:
    """The draft base equals the id the run pins as its commit, for the shared SKY-990 folder too."""
    root = _folder(
        tmp_path,
        {
            "src/main.py": "x = 1\n",
            "README.md": "hi\n",
            ".env": "KEY=1\n",
            ".git/HEAD": "ref\n",
            ".gitignore": "*.log\n",
            "a.log": "1\n",
            "a-b.txt": "1\n",
        },
    )

    assert LocalFolderBrowser(root).branch == folder_source_id(root) == SHARED_VECTOR_ID


@pytest.mark.usefixtures("local_mode")
def test_a_cut_listing_still_pins_the_full_source_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A folder past the entry cap hashes all of its files, so the base still equals the run's id."""
    root = _folder(tmp_path, {"a.py": "", "b.py": "", "c.py": ""})
    full = folder_source_id(root)
    monkeypatch.setattr(repo_browser, "FOLDER_ENTRIES_MAX", 2)

    browser = LocalFolderBrowser(root)

    assert browser._truncated
    assert browser.branch == full


@pytest.mark.usefixtures("local_mode")
def test_reading_a_local_folder_leaves_it_unchanged(tmp_path: Path) -> None:
    """Listing, reading and hashing the folder write nothing to it."""
    root = _folder(tmp_path, {"README.md": "# Shop\n", "src/app.py": "x = 1\n"})
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}

    browser = LocalFolderBrowser(root)
    browser.preload_key_files()
    browser.read_repo_file("src/app.py")
    browser.list_repo_folder("src")
    browser.summary()

    assert {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()} == before


@pytest.mark.usefixtures("local_mode")
def test_a_padded_path_reads_the_stripped_name(tmp_path: Path) -> None:
    """The read tools strip spaces and slashes, as the draft tools do, so a padded path reads the plain file."""
    root = _folder(tmp_path, {"notes": "plain\n", "dir/a.py": "x = 1\n"})
    browser = LocalFolderBrowser(root)

    assert browser.read_repo_file(" notes ") == "   1 plain"
    assert LocalFolderBrowser(root).read_repo_file(" /notes/ ") == "   1 plain"
    assert isinstance(browser.list_repo_folder(" dir "), str)
    assert isinstance(_browser(["src/app.py"]).list_repo_folder(" src "), str)


@pytest.mark.usefixtures("local_mode")
def test_a_linked_folder_root_is_refused_and_a_linked_parent_is_not(tmp_path: Path) -> None:
    """The run refuses a linked root, so the agent does too; a link above the folder still works."""
    root = _folder(tmp_path / "real" / "shop", {"app.py": "x = 1\n"})
    (tmp_path / "shop-link").symlink_to(root)
    (tmp_path / "parent-link").symlink_to(tmp_path / "real")

    with pytest.raises(FolderReadRefusedError, match="The folder is a link"):
        LocalFolderBrowser(tmp_path / "shop-link")
    with pytest.raises(FolderReadRefusedError, match="The folder is a link"):
        read_folder_text(tmp_path / "shop-link", "app.py", 100, {"app.py"})
    assert LocalFolderBrowser(tmp_path / "parent-link" / "shop").branch == folder_source_id(root)


@pytest.mark.usefixtures("local_mode")
def test_a_folder_above_the_pack_cap_but_below_the_read_limit_opens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The run's cap is on the compressed pack, so raw files above it still open for the agent."""
    monkeypatch.setattr(repo_drafts, "MAX_ARCHIVE_BYTES", 1000)
    # raising=False: the browser must not take the pack cap back, by import or by name.
    monkeypatch.setattr(repo_browser, "MAX_ARCHIVE_BYTES", 1000, raising=False)
    monkeypatch.setattr(repo_browser, "LOCAL_FOLDER_READ_BYTES", 4000)
    root = _folder(tmp_path, {"big.txt": "a" * 2000})

    browser = LocalFolderBrowser(root)

    assert browser.branch == folder_source_id(root)


@pytest.mark.usefixtures("local_mode")
def test_a_folder_above_the_read_limit_is_refused_as_too_much_for_the_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The refusal names the setup agent's read limit, not a run limit."""
    monkeypatch.setattr(repo_browser, "LOCAL_FOLDER_READ_BYTES", 4000)
    root = _folder(tmp_path, {"big.txt": "a" * 5000})

    with pytest.raises(FolderReadRefusedError, match="more than the setup agent can read") as refused:
        LocalFolderBrowser(root)

    assert "for a run" not in str(refused.value)


@pytest.mark.usefixtures("local_mode")
def test_the_read_limit_refusal_names_the_real_limit_in_gigabytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The refusal shows the real limit as "1 GB", not as a count of megabytes."""
    big = {"path": "big.bin", "type": "file", "size": repo_browser.LOCAL_FOLDER_READ_BYTES + 1}
    monkeypatch.setattr(repo_browser, "folder_entries", lambda root, limit: ([big], False))

    with pytest.raises(FolderReadRefusedError) as refused:
        LocalFolderBrowser(tmp_path)

    assert str(refused.value) == (
        "The folder holds more than 1 GB of files, which is more than the setup agent can read. "
        "Ask the user to pick a smaller folder."
    )


def test_a_git_source_names_itself_a_repository_and_a_local_one_a_folder() -> None:
    """The agent's error texts say "repository" for a host and "folder" for a local folder."""
    assert repo_browser.source_noun("github") == "repository"
    assert repo_browser.source_noun(None) == "repository"
    assert repo_browser.source_noun(LOCAL_REPO_PROVIDER) == "folder"
    assert _browser([]).read_repo_file("a.py") == {
        "error": "No file named 'a.py' in the repository. Check the tree for the exact path."
    }


def _tarball(members: list[tarfile.TarInfo], data: dict[str, bytes]) -> bytes:
    """Build a gzip tar archive from raw members, as a hostile or odd host could send it.

    Args:
        members: The members, in order.
        data: Maps a file member's name to its bytes.

    Returns:
        The archive.
    """
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "abc"}) as tar:
        for member in members:
            body = data.get(member.name)
            if body is not None:
                member.size = len(body)
            tar.addfile(member, io.BytesIO(body) if body is not None else None)
    return out.getvalue()


def _member(name: str, kind: bytes = tarfile.REGTYPE, *, mode: int = 0o644, link: str = "") -> tarfile.TarInfo:
    """Build one tar member.

    Args:
        name: The member's path.
        kind: The member's tar type.
        mode: The member's mode bits.
        link: The link target, for a link.

    Returns:
        The member.
    """
    info = tarfile.TarInfo(name)
    info.type, info.mode, info.linkname = kind, mode, link
    return info


def _unpacked(archive: bytes) -> dict[str, tuple[bytes, int] | None]:
    """Read a checkout archive.

    Args:
        archive: The archive from :func:`checkout_tarball`.

    Returns:
        Maps each path to its bytes and mode, or None for a folder.
    """
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        return {
            m.name: (tar.extractfile(m).read(), m.mode) if m.isfile() else None  # type: ignore[union-attr]
            for m in tar
        }


def test_a_checkout_keeps_only_folders_and_files_inside_the_top_folder() -> None:
    """Check that the top folder goes, a script keeps its run bit, and links and escaping paths are dropped."""
    archive = _tarball(
        [
            _member("acme-shop-abc/", tarfile.DIRTYPE, mode=0o775),
            _member("acme-shop-abc/src/", tarfile.DIRTYPE),
            _member("acme-shop-abc/src/app.py"),
            _member("acme-shop-abc/run.sh", mode=0o4755),
            _member("acme-shop-abc/passwd", tarfile.SYMTYPE, link="/etc/passwd"),
            _member("acme-shop-abc/hard", tarfile.LNKTYPE, link="acme-shop-abc/src/app.py"),
            _member("acme-shop-abc/../evil.txt"),
            _member("/abs.txt"),
        ],
        {
            "acme-shop-abc/src/app.py": b"print(1)",
            "acme-shop-abc/run.sh": b"#!/bin/sh",
            "acme-shop-abc/../evil.txt": b"x",
            "/abs.txt": b"x",
        },
    )
    assert _unpacked(checkout_tarball(archive)) == {
        "src": None,
        "src/app.py": (b"print(1)", 0o644),
        "run.sh": (b"#!/bin/sh", 0o755),
    }


def _stream_bytes(archive: bytes) -> int:
    """Return the unpacked bytes that a tar read uses up to the end of its last member.

    Args:
        archive: A gzip tar archive.

    Returns:
        The offset after the last member's data.
    """
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        tar.getmembers()
        return tar.offset


def test_a_checkout_above_the_workspace_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that an archive whose unpacked stream passes the cap gives a clear error, and one at the cap passes."""
    archive = _tarball([_member("top/a.bin"), _member("top/b.bin")], {"top/a.bin": b"a" * 600, "top/b.bin": b"b" * 400})
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", _stream_bytes(archive))
    assert set(_unpacked(checkout_tarball(archive))) == {"a.bin", "b.bin"}
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", _stream_bytes(archive) - 1)
    with pytest.raises(RepoCheckoutError, match="too large for the chat workspace"):
        checkout_tarball(archive)


def test_a_checkout_of_empty_entries_counts_their_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that folders and dropped links with no file bytes still count against the size cap."""
    members = [_member(f"top/d{i}/", tarfile.DIRTYPE) for i in range(50)]
    members += [_member(f"top/l{i}", tarfile.SYMTYPE, link="/etc/passwd") for i in range(50)]
    archive = _tarball(members, {})
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", 10_000)
    with pytest.raises(RepoCheckoutError, match="too large for the chat workspace"):
        checkout_tarball(archive)


def test_a_checkout_above_the_entry_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that an archive with more entries than the cap gives a clear error, and one at the cap passes."""
    archive = _tarball([_member("top/", tarfile.DIRTYPE), _member("top/a"), _member("top/b")], {"top/a": b"a"})
    monkeypatch.setattr(repo_browser, "FOLDER_ENTRIES_MAX", 3)
    assert set(_unpacked(checkout_tarball(archive))) == {"a", "b"}
    monkeypatch.setattr(repo_browser, "FOLDER_ENTRIES_MAX", 2)
    with pytest.raises(RepoCheckoutError, match="more than 2 entries"):
        checkout_tarball(archive)


def test_a_checkout_read_keeps_no_member_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the read clears each member it reads, so a long archive does not fill memory."""
    archive = _tarball([_member(f"top/f{i}") for i in range(20)], {})
    sizes: list[int] = []
    read = tarfile.TarFile.next

    def spy_next(tar: tarfile.TarFile) -> tarfile.TarInfo | None:
        """Record how many members the read holds, then read the next one."""
        if isinstance(tar.fileobj, tarfile._Stream):
            sizes.append(len(tar.members))
        return read(tar)

    monkeypatch.setattr(tarfile.TarFile, "next", spy_next)
    assert len(_unpacked(checkout_tarball(archive))) == 20
    assert sizes
    assert max(sizes) <= 1


def test_a_checkout_that_is_not_an_archive_is_refused() -> None:
    """Check that bytes that are not a gzip tar give a clear error."""
    with pytest.raises(RepoCheckoutError, match="not readable"):
        checkout_tarball(b"<html>rate limited</html>")


def test_the_tarball_download_names_the_ref_and_refuses_a_cut_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the tarball URL for a branch with a slash and for the default branch, and the compressed cap."""
    calls: list[tuple[str, dict[str, str], int]] = []
    cut: list[bool] = [False]

    def download(url: str, *, provider: str, headers: dict[str, str], max_bytes: int) -> tuple[bytes, bool]:
        """Record the request.

        Args:
            url: The URL.
            provider: Not used.
            headers: The headers.
            max_bytes: The download cap.

        Returns:
            Fake bytes, cut when the test says so.
        """
        calls.append((url, headers, max_bytes))
        return b"tar", cut[0]

    monkeypatch.setattr(repo_browser.transport, "download", download)
    assert fetch_repo_tarball("tok", "acme/shop", "feature/x") == b"tar"
    assert fetch_repo_tarball(None, "acme/shop", "") == b"tar"
    assert [url for url, _, _ in calls] == [
        "https://api.github.com/repos/acme/shop/tarball/feature%2Fx",
        "https://api.github.com/repos/acme/shop/tarball",
    ]
    assert calls[0][1]["Authorization"] == "Bearer tok"
    assert "Authorization" not in calls[1][1]
    assert calls[0][2] == repo_drafts.MAX_ARCHIVE_BYTES
    cut[0] = True
    with pytest.raises(RepoCheckoutError, match="too large for the chat workspace"):
        fetch_repo_tarball("tok", "acme/shop", "main")
    with pytest.raises(RepoCheckoutError, match="GitHub did not send"):
        fetch_repo_tarball("tok", "not a repo", "main")


def test_a_checkout_fetch_reads_a_public_repository_when_the_token_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a token lookup failure downloads anonymously, and the token is read only when the fetch runs."""
    seen: list[dict[str, str]] = []
    reads: list[int] = []

    def download(url: str, *, provider: str, headers: dict[str, str], max_bytes: int) -> tuple[bytes, bool]:
        """Record the headers and send a small tarball.

        Args:
            url: Not used.
            provider: Not used.
            headers: The headers.
            max_bytes: Not used.

        Returns:
            The archive.
        """
        seen.append(headers)
        return _tarball([_member("top/a.txt")], {"top/a.txt": b"a"}), False

    def broken_token() -> str:
        """Fail like a vault outage.

        Raises:
            RuntimeError: Always.
        """
        reads.append(1)
        raise RuntimeError("vault down")

    monkeypatch.setattr(repo_browser.transport, "download", download)
    fetch = checkout_fetcher(broken_token, "acme/shop", "main")
    assert reads == []
    assert _unpacked(fetch()) == {"a.txt": (b"a", 0o644)}
    assert reads == [1]
    assert "Authorization" not in seen[0]


def test_a_mac_checkout_uses_the_macs_git_and_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app pins and packs a chat checkout with the Mac's own git, never a Skynet token (SKY-1249)."""
    commit = "d" * 40
    monkeypatch.setattr(repo_browser.git_access, "method_for", lambda provider: "ssh")
    monkeypatch.setattr(repo_browser.git_access, "resolve_commit", lambda method, name, branch: commit)
    packed: list[tuple[str, str, str]] = []

    def archive(method: str, name: str, ref: str, max_bytes: int) -> bytes:
        """Record the pack and give a one-file archive under ``repo/``.

        Args:
            method: The picked method.
            name: The repository.
            ref: The commit.
            max_bytes: The size cap.

        Returns:
            The archive.
        """
        packed.append((method, name, ref))
        return _tarball([_member("repo/a.txt")], {"repo/a.txt": b"a"})

    monkeypatch.setattr(repo_browser.git_access, "checkout_archive", archive)
    monkeypatch.setattr(repo_browser.transport, "download", lambda *args, **kwargs: pytest.fail("used the GitHub API"))

    def no_token() -> str:
        """Fail if the checkout reads a Skynet token.

        Returns:
            Never.
        """
        pytest.fail("read a Skynet token")

    assert checkout_commit(no_token, "acme/shop", "main") == commit
    assert _unpacked(checkout_fetcher(no_token, "acme/shop", "main")()) == {"a.txt": (b"a", 0o644)}
    assert packed == [("ssh", "acme/shop", commit)]


def test_a_failed_mac_checkout_is_a_checkout_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A git failure on the Mac becomes a checkout error with git's reason (SKY-1249)."""
    monkeypatch.setattr(repo_browser.git_access, "method_for", lambda provider: "gh")

    def refuse(method: str, name: str, branch: str | None) -> str:
        """Fail as git does without access.

        Raises:
            RepoFetchError: Always.
        """
        raise RepoFetchError("git ls-remote failed.")

    monkeypatch.setattr(repo_browser.git_access, "resolve_commit", refuse)
    with pytest.raises(RepoCheckoutError, match="git ls-remote failed"):
        checkout_fetcher(None, "acme/shop", "main")()
    assert checkout_commit(None, "acme/shop", "main") == "main"


def test_a_too_large_mac_checkout_is_a_permanent_checkout_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Mac checkout above the size cap fails the same way on every try, so it is permanent (SKY-1262)."""
    monkeypatch.setattr(repo_browser.git_access, "method_for", lambda provider: "ssh")

    def too_large(method: str, name: str, ref: str, max_bytes: int) -> bytes:
        """Fail as an archive above the cap does.

        Raises:
            RepoTooLargeError: Always.
        """
        raise repo_browser.git_access.RepoTooLargeError("acme/shop is larger than 1 MB compressed.")

    monkeypatch.setattr(repo_browser.git_access, "checkout_archive", too_large)
    with pytest.raises(RepoCheckoutError, match="larger than") as refused:
        checkout_fetcher(None, "acme/shop", "d" * 40)()
    assert refused.value.permanent
