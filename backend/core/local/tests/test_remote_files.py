"""Tests for the files that a paired phone can read (SKY-1711)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from core.local import folder_tree
from core.local.remote.handlers import files as files_module
from core.local.remote.handlers.files import (
    MAX_PATH,
    MAX_PICTURE_BYTES,
    MAX_RESULTS,
    MAX_TEXT_BYTES,
    PAGE_ENTRIES,
    PART_BYTES,
    FileAccess,
    FileRefusedError,
    ProjectFiles,
    is_plain_path,
)
from core.tests.windows_paths import make_junction, on_windows

PNG = b"\x89PNG\r\n\x1a\n"

ESCAPES = [
    "..",
    "../outside/secret.txt",
    "src/../../outside/secret.txt",
    "src/./main.py",
    "src//main.py",
    "src/",
    "/etc/passwd",
    "/",
]
WINDOWS_FORMS = [
    "C:\\Users\\a\\secret.txt",
    "C:/Users/a/secret.txt",
    "C:secret.txt",
    "\\\\server\\share\\secret.txt",
    "//server/share/secret.txt",
    "\\\\?\\C:\\secret.txt",
    "\\\\.\\PhysicalDrive0",
    "\\??\\C:\\secret.txt",
    "\\secret.txt",
    "src\\main.py",
    "..\\outside\\secret.txt",
    "GIT~1/config",
    "ENV~1",
    "ENVLOC~1.TXT",
    "src/PROGRA~12",
    ".env::$DATA",
    "src/main.py::$DATA",
    "src/main.py:stream",
    "src::$INDEX_ALLOCATION/main.py",
    ".env.",
    ".env ",
    ".git./config",
    ".git /config",
    "src/main.py.",
    "src/main.py ",
    "src /main.py",
    "NUL",
    "nul.txt",
    "src/COM1",
    "CON .txt",
    "lpt¹.log",
    "CONIN$",
    "src/main.py\0.txt",
    "src/ma\nin.py",
]
PRIVATE = [
    ".env",
    ".ENV",
    ".Env.local",
    "src/.env.production",
    ".git",
    ".git/config",
    ".Git/config",
    ".GIT/HEAD",
    "id_rsa",
    "ID_RSA",
    "certs/server.pem",
    "certs/SERVER.Key",
    "certs/a.p12",
    "certs/a.PFX",
    ".ssh/config",
    ".SSH/config",
    ".aws/credentials",
    ".gnupg/key",
    ".netrc",
    ".npmrc",
    ".pypirc",
]


def _write(root: Path, files: dict[str, str | bytes]) -> Path:
    """Write files below a folder.

    Args:
        root: The folder.
        files: Root-relative path to content.

    Returns:
        The folder.
    """
    root.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
    return root


class Computer:
    """The handler with limits that a test can change, and its log."""

    def __init__(self, root: Path) -> None:
        """Approve one folder.

        Args:
            root: The folder.
        """
        self.root = root
        self.folders = {"f1": root}
        self.log: list[FileAccess] = []
        self.files = ProjectFiles(lambda: self.folders, self.log.append)

    def names(self, path: str = "") -> list[str]:
        """List the names of the first page of a folder.

        Args:
            path: The path of the folder.

        Returns:
            The names.
        """
        return [entry["name"] for entry in self.files.list("p1", "f1", path)["entries"]]

    def found(self, query: str) -> list[str]:
        """Search by name.

        Args:
            query: The text to look for.

        Returns:
            The paths.
        """
        return [entry["path"] for entry in self.files.search("p1", "f1", query)["results"]]

    def read(self, path: str) -> dict[str, Any]:
        """Read the first part of a file.

        Args:
            path: The path of the file.

        Returns:
            The answer.
        """
        return self.files.read("p1", "f1", path)

    def read_all(self, path: str) -> bytes:
        """Read each part of a file.

        Args:
            path: The path of the file.

        Returns:
            All bytes that the phone gets.
        """
        answer = self.read(path)
        data = answer["data"]
        while answer["next"] is not None:
            assert answer["next"] == len(data)
            answer = self.files.read("p1", "f1", path, answer["next"], answer["version"])
            data += answer["data"]
        return data


@pytest.fixture
def computer(tmp_path: Path) -> Computer:
    """Make a computer with one approved folder and a secret beside it.

    Args:
        tmp_path: Scratch folder.

    Returns:
        The computer.
    """
    _write(tmp_path / "outside", {"secret.txt": "secret"})
    files: dict[str, str | bytes] = {"README.md": "# Hi\n", "src/main.py": "x = 1\n", "src/lib/a.py": "a\n"}
    return Computer(_write(tmp_path / "app", files))


def _refusal(call: Callable[[], object]) -> str:
    """Run a command that the computer must refuse.

    Args:
        call: The command.

    Returns:
        The code of the refusal.
    """
    with pytest.raises(FileRefusedError) as error:
        call()
    return error.value.code


def _refused_everywhere(computer: Computer, path: str) -> set[str]:
    """Read a path as a file, and list it as a folder.

    Args:
        computer: The computer.
        path: The path.

    Returns:
        The codes of both refusals.
    """
    return {_refusal(lambda: computer.read(path)), _refusal(lambda: computer.files.list("p1", "f1", path))}


def test_a_phone_lists_folders_first_and_reads_a_file(computer: Computer) -> None:
    """A folder gives its names, and a file its text."""
    _write(computer.root, {"Zoo.txt": "z", "apple.txt": "a"})
    answer = computer.files.list("p1", "f1")
    assert answer == {
        "entries": [
            {"name": "src", "type": "dir"},
            {"name": "apple.txt", "type": "file", "size": 1},
            {"name": "README.md", "type": "file", "size": 5},
            {"name": "Zoo.txt", "type": "file", "size": 1},
        ],
        "next": None,
    }
    assert computer.names("src") == ["lib", "main.py"]
    part = computer.read("src/lib/a.py")
    version = part.pop("version")
    assert version
    assert part == {"kind": "text", "size": 2, "data": b"a\n", "next": None, "cut": False}


@pytest.mark.parametrize("path", [*ESCAPES, *WINDOWS_FORMS])
def test_a_path_that_is_not_plain_is_refused_on_every_system(computer: Computer, path: str) -> None:
    """The check is only about the text, so it holds before the disk is asked."""
    assert not is_plain_path(path)
    assert _refused_everywhere(computer, path) == {"private"}


@pytest.mark.parametrize("path", WINDOWS_FORMS)
def test_a_real_file_with_a_windows_form_is_refused(computer: Computer, path: str) -> None:
    """On a system that allows such a name, the file stays out of the read, the list and the search."""
    if "\0" in path or path.startswith("/") or os.name == "nt":
        pytest.skip("No system can hold this name.")
    _write(computer.root, {path: "secret"})
    assert _refusal(lambda: computer.read(path)) == "private"
    first, _, last = path.rpartition("/")
    listed = {*computer.names(), *(computer.names(first) if first in computer.names() else [])}
    assert last not in listed
    assert not [found for found in computer.found(last.strip()) if found == path]


def test_plain_names_stay_plain() -> None:
    """Names of real projects pass."""
    for path in ("a", "src/main.py", "קבצים/קובץ.txt", "a b/c d.txt", "[id]/page.tsx", "...a", "console.ts", "a~b.txt"):
        assert is_plain_path(path)
    assert not is_plain_path("")
    assert not is_plain_path("a" * (MAX_PATH + 1))
    assert not is_plain_path("\udc80.txt")


@pytest.mark.parametrize("path", PRIVATE)
def test_a_private_file_is_refused_in_any_letter_case(computer: Computer, path: str) -> None:
    """Secrets, git data and key files stay out of the read, the list and the search."""
    _write(computer.root, {path: "secret"} if path != ".git" else {".git/x": "secret"})
    assert _refused_everywhere(computer, path) == {"private"}
    first, *_, last = path.split("/") if "/" in path else (path, path)
    assert first == "certs" or first == "src" or first not in computer.names()
    if first in computer.names():
        assert last not in computer.names(first)
    assert computer.found(last) == []


def test_an_ignored_file_is_refused(computer: Computer) -> None:
    """The rules of each ``.gitignore`` hold, also in another letter case."""
    _write(
        computer.root,
        {
            ".gitignore": "*.log\nbuild/\nLocal.json\n!keep.log\n",
            "a.log": "1",
            "keep.log": "1",
            "build/out.txt": "1",
            "local.json": "1",
            "src/.gitignore": "/main.py\n",
            "node_modules/a.js": "1",
        },
    )
    for path in ("a.log", "build/out.txt", "local.json", "src/main.py", "node_modules/a.js"):
        assert _refusal(lambda path=path: computer.read(path)) == "not_found"
        assert computer.found(path.rpartition("/")[2]) == []
    assert computer.names() == ["src", ".gitignore", "keep.log", "README.md"]
    assert computer.names("src") == ["lib", ".gitignore"]
    for path in ("build", "node_modules"):
        assert _refusal(lambda path=path: computer.names(path)) == "not_found"
    assert computer.read_all("keep.log") == b"1"


def test_an_approved_folder_inside_a_repository_follows_the_rules_above_it(tmp_path: Path) -> None:
    """The ``.gitignore`` at the top of the repository names files in the approved folder."""
    _write(
        tmp_path / "repo",
        {
            ".git/HEAD": "ref",
            ".gitignore": "secrets.json\n/packages/app/local.txt\n",
            "packages/.gitignore": "*.tmp\n",
            "packages/app/secrets.json": "1",
            "packages/app/local.txt": "1",
            "packages/app/a.tmp": "1",
            "packages/app/main.py": "1",
        },
    )
    computer = Computer(tmp_path / "repo/packages/app")
    assert computer.names() == ["main.py"]
    assert _refusal(lambda: computer.read("secrets.json")) == "not_found"


@pytest.mark.parametrize(
    "folder", ["secrets", "secrets/app", "SECRETS/app", "node_modules/lib", ".git/hooks", ".env.d/app", ".ssh/app"]
)
def test_an_approved_folder_in_an_ignored_folder_gives_nothing(tmp_path: Path, folder: str) -> None:
    """Git ignores everything below an ignored folder, also when the person approved a folder in it."""
    _write(tmp_path / "repo", {".git/HEAD": "ref", ".gitignore": "secrets/\n", f"{folder}/token.txt": "1"})
    computer = Computer(tmp_path / "repo" / folder)
    assert _refusal(computer.names) == "not_found"
    assert _refusal(lambda: computer.read("token.txt")) == "not_found"
    assert _refusal(lambda: computer.found("token")) == "not_found"


def test_another_letter_case_does_not_reach_a_file(computer: Computer) -> None:
    """The path must be the exact name on the disk, so no second name gets past a rule."""
    assert _refusal(lambda: computer.read("src/MAIN.PY")) == "not_found"
    assert _refusal(lambda: computer.names("SRC")) == "not_found"


def test_a_link_is_refused(computer: Computer, tmp_path: Path) -> None:
    """A link to a file or a folder is refused, also when it stays inside."""
    (computer.root / "out.txt").symlink_to(tmp_path / "outside/secret.txt")
    (computer.root / "out").symlink_to(tmp_path / "outside", target_is_directory=True)
    (computer.root / "in.md").symlink_to(computer.root / "README.md")
    for path in ("out.txt", "out", "out/secret.txt", "in.md"):
        assert _refused_everywhere(computer, path) == {"private"}
    assert computer.names() == ["src", "README.md"]
    assert computer.found("secret") == []


def test_windows_does_not_look_at_the_name_of_an_open_file_again(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link that took the name could lead to a server, and Windows would send the user's login there."""
    looked: list[Path] = []
    monkeypatch.setattr(files_module, "IS_WINDOWS", True)
    monkeypatch.setattr(files_module, "_check_opened", lambda path, _descriptor: looked.append(path))
    assert computer.read_all("README.md")
    assert set(looked) == {computer.root}


def test_an_approved_folder_that_became_a_link_is_refused(computer: Computer, tmp_path: Path) -> None:
    """The computer approved the folder and not the target of a link, at any part of the path."""
    app = computer.root
    app.rename(tmp_path / "moved")
    app.symlink_to(tmp_path / "outside", target_is_directory=True)
    assert _refusal(lambda: computer.read("secret.txt")) in {"private", "not_found"}
    assert _refusal(computer.names) in {"private", "not_found"}

    (tmp_path / "door").symlink_to(tmp_path / "moved", target_is_directory=True)
    computer.folders = {"f1": tmp_path / "door/src"}
    assert _refusal(lambda: computer.read("main.py")) == "private"


@pytest.mark.skipif(os.name == "nt", reason="An open folder cannot move on Windows.")
@pytest.mark.parametrize("moment", ["open_file", "_check_opened", "_part"])
@pytest.mark.parametrize("what", ["file", "folder", "root"])
def test_a_link_that_changes_during_the_read_never_gives_its_target(
    computer: Computer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moment: str, what: str
) -> None:
    """A file, a folder or the approved folder becomes a link at each step of the read."""
    _write(tmp_path / "outside", {"src/main.py": "secret", "main.py": "secret"})
    place, target = {
        "file": (computer.root / "src/main.py", tmp_path / "outside/main.py"),
        "folder": (computer.root / "src", tmp_path / "outside"),
        "root": (computer.root, tmp_path / "outside"),
    }[what]
    real = getattr(files_module, moment)

    def swap(*args: Any) -> Any:
        """Put a link in the place of the real entry, then go on.

        Args:
            args: The arguments of the real function.

        Returns:
            Its result.
        """
        if not place.is_symlink() and (moment != "_check_opened" or args[0].name == "main.py"):
            place.rename(tmp_path / "moved")
            place.symlink_to(target)
        return real(*args)

    monkeypatch.setattr(files_module, moment, swap)
    if moment == "_part":
        # The file was open and checked, so the phone gets its own content.
        assert computer.read("src/main.py")["data"] == b"x = 1\n"
    else:
        assert _refusal(lambda: computer.read("src/main.py")) in {"private", "not_found"}
    assert place.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="An open folder cannot move on Windows.")
def test_a_folder_that_becomes_a_link_during_a_walk_lists_nothing_of_its_target(
    computer: Computer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The walk lists the folder that is open, and never the one that took its path."""
    real = folder_tree.open_folder

    def swap(folder: int, name: str) -> int:
        """Replace ``src`` with a link after it is open.

        Args:
            folder: The open folder above.
            name: The name to open.

        Returns:
            The open folder.
        """
        descriptor = real(folder, name)
        if name == "src" and not (computer.root / "src").is_symlink():
            (computer.root / "src").rename(tmp_path / "moved")
            (computer.root / "src").symlink_to(tmp_path / "outside")
        return descriptor

    monkeypatch.setattr(folder_tree, "open_folder", swap)
    assert computer.found("secret") == []
    assert (computer.root / "src").is_symlink()


def test_a_file_that_another_one_replaced_is_refused(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """The open file must still be the one at the path."""
    real = files_module.open_file

    def swap(folder: int, name: str) -> int:
        """Replace the file after it is open.

        Args:
            folder: The open folder.
            name: The name of the file.

        Returns:
            The open file.
        """
        descriptor = real(folder, name)
        _write(computer.root, {"new": "new"}).joinpath("new").replace(computer.root / "README.md")
        return descriptor

    monkeypatch.setattr(files_module, "open_file", swap)
    assert _refusal(lambda: computer.read("README.md")) == "changed"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Only Unix has named pipes.")
def test_a_pipe_does_not_block(computer: Computer) -> None:
    """Something that is not a file is not in the list."""
    os.mkfifo(computer.root / "pipe")
    assert _refusal(lambda: computer.read("pipe")) == "not_found"
    assert "pipe" not in computer.names()


def test_off_means_refused(computer: Computer) -> None:
    """With files off, or for a folder that is not approved, each command is refused and reads nothing."""
    assert _refusal(lambda: computer.files.list("p1", "other")) == "not_allowed"
    computer.folders = {}
    assert _refusal(lambda: computer.files.list("p1", "f1")) == "not_allowed"
    assert _refusal(lambda: computer.files.search("p1", "f1", "main")) == "not_allowed"
    assert _refusal(lambda: computer.read("README.md")) == "not_allowed"


def test_files_that_go_off_during_a_command_give_nothing(computer: Computer) -> None:
    """The computer checks the limits again before it answers, and at the next part."""
    answers: Iterator[dict[str, Path]]
    for call in (
        lambda files: files.list("p1", "f1"),
        lambda files: files.search("p1", "f1", "main"),
        lambda files: files.search("p1", "f1", "e" * 5),
        lambda files: files.read("p1", "f1", "README.md"),
    ):
        answers = iter([{"f1": computer.root}, {}])
        files = ProjectFiles(lambda answers=answers: next(answers), computer.log.append)
        assert _refusal(lambda call=call, files=files: call(files)) == "not_allowed"

    _write(computer.root, {"big.txt": "a" * (PART_BYTES + 1)})
    first = computer.read("big.txt")
    computer.folders = {}
    assert _refusal(lambda: computer.files.read("p1", "f1", "big.txt", first["next"], first["version"])) == (
        "not_allowed"
    )


def test_a_folder_comes_in_pages(computer: Computer) -> None:
    """Pages of 500 hold each name one time, also when the folder changes between them."""
    many = _write(computer.root / "many", {f"f{index:04}": "" for index in range(2 * PAGE_ENTRIES)})
    (many / "sub").mkdir()
    first = computer.files.list("p1", "f1", "many")
    assert len(first["entries"]) == PAGE_ENTRIES
    (many / "f0000").unlink()
    names = [entry["name"] for entry in first["entries"]]
    after = first["next"]
    while after is not None:
        page = computer.files.list("p1", "f1", "many", after)
        assert len(page["entries"]) <= PAGE_ENTRIES
        names += [entry["name"] for entry in page["entries"]]
        after = page["next"]
    assert names == ["sub", *(f"f{index:04}" for index in range(2 * PAGE_ENTRIES))]


def test_the_search_finds_names_and_stops_at_its_limit(computer: Computer) -> None:
    """Letter case and the form of an accent do not matter. The answer says when there can be more."""
    _write(computer.root, {"docs/Cafe\u0301.txt": "", "docs/קובץ בדיקה.txt": ""})
    assert computer.found("MAIN") == ["src/main.py"]
    assert computer.found("caf\u00e9") == ["docs/Cafe\u0301.txt"]
    assert computer.found("בדיקה") == ["docs/קובץ בדיקה.txt"]
    assert computer.found("lib/a") == ["src/lib/a.py"]
    assert computer.found("lib") == []
    assert _refusal(lambda: computer.found("  ")) == "invalid"

    _write(computer.root / "many", {f"hit{index}": "" for index in range(MAX_RESULTS)})
    answer = computer.files.search("p1", "f1", "hit")
    assert (len(answer["results"]), answer["cut"]) == (MAX_RESULTS, False)
    _write(computer.root / "many", {"hit-more": ""})
    answer = computer.files.search("p1", "f1", "hit")
    assert (len(answer["results"]), answer["cut"]) == (MAX_RESULTS, True)


def test_the_search_stops_in_a_very_large_folder(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the most entries of a tree, the answer says that there can be more."""
    monkeypatch.setattr(files_module, "FOLDER_ENTRIES_MAX", 2)
    assert computer.files.search("p1", "f1", "main") == {"results": [], "cut": True}


def test_a_large_text_file_shows_its_first_part(computer: Computer) -> None:
    """Text stops at 1 MB, comes in parts, and never ends in half a character."""
    _write(computer.root, {"whole.txt": "a" * MAX_TEXT_BYTES, "large.txt": "a" + "ש" * MAX_TEXT_BYTES})
    whole = computer.read("whole.txt")
    assert (whole["cut"], len(whole["data"])) == (False, PART_BYTES)
    assert len(computer.read_all("whole.txt")) == MAX_TEXT_BYTES
    large = computer.read("large.txt")
    assert (large["cut"], large["size"]) == (True, 2 * MAX_TEXT_BYTES + 1)
    text = computer.read_all("large.txt").decode()
    assert text == "a" + "ש" * (MAX_TEXT_BYTES // 2 - 1)


def test_the_parts_of_a_file_come_from_one_state(computer: Computer) -> None:
    """A file that changes between two parts is refused, and a part past the end too."""
    _write(computer.root, {"big.txt": "a" * (PART_BYTES + 1)})
    first = computer.read("big.txt")
    _write(computer.root, {"big.txt": "b" * (PART_BYTES + 2)})
    read = computer.files.read
    assert _refusal(lambda: read("p1", "f1", "big.txt", first["next"], first["version"])) == "changed"
    assert _refusal(lambda: read("p1", "f1", "big.txt", first["next"])) == "changed"
    version = computer.read("big.txt")["version"]
    assert _refusal(lambda: read("p1", "f1", "big.txt", 10 * PART_BYTES, version)) == "invalid"
    assert _refusal(lambda: read("p1", "f1", "big.txt", -1, version)) == "invalid"


def test_a_picture_has_its_own_limit(computer: Computer) -> None:
    """A picture up to 5 MB comes in full. A larger one gives only its size."""
    picture = PNG + b"\0" * (MAX_PICTURE_BYTES - len(PNG))
    _write(computer.root, {"a.png": picture, "b.png": picture + b"\0", "c.png": PNG})
    assert computer.read("a.png")["kind"] == "picture"
    assert computer.read_all("a.png") == picture
    assert computer.read_all("c.png") == PNG
    large = computer.read("b.png")
    assert (large["kind"], large["size"], large["data"], large["next"], large["cut"]) == (
        "picture",
        MAX_PICTURE_BYTES + 1,
        b"",
        None,
        True,
    )


@pytest.mark.parametrize("content", [b"\x7fELF\0\1", b"%PDF-1.7\n\xff\xfe\xfd", b"\xf9\xec\xe5\xed", b"a" * 99 + b"\0"])
def test_a_binary_file_gives_only_its_size(computer: Computer, content: bytes) -> None:
    """A phone gets no bytes of a file that is not text and not a picture."""
    _write(computer.root, {"tool.bin": content})
    part = computer.read("tool.bin")
    assert (part["kind"], part["size"], part["data"], part["next"]) == ("binary", len(content), b"", None)


@pytest.mark.parametrize(
    ("content", "text"),
    [
        (b"", ""),
        ("שלום עולם\n".encode(), "שלום עולם\n"),
        ("שלום\r\n".encode("utf-8-sig"), "שלום\r\n"),
        ("שלום".encode("utf-16"), "שלום"),
        (b"\xfe\xff" + "שלום".encode("utf-16-be"), "שלום"),
    ],
)
def test_empty_and_hebrew_files_are_text(computer: Computer, content: bytes, text: str) -> None:
    """The phone always gets UTF-8, also from the encodings of Windows."""
    _write(computer.root, {"a.txt": content})
    part = computer.read("a.txt")
    assert (part["kind"], part["data"].decode(), part["cut"]) == ("text", text, False)


def test_each_command_is_in_the_log(computer: Computer) -> None:
    """The log has the folder, path, phone and time, also of a refused path. It comes before the work."""
    computer.names("src")
    computer.found("main")
    computer.read("README.md")
    _refusal(lambda: computer.read(".env"))
    lines = [(line.phone_id, line.command, line.folder_id, line.path) for line in computer.log]
    assert lines == [
        ("p1", "list", "f1", "src"),
        ("p1", "search", "f1", "main"),
        ("p1", "read", "f1", "README.md"),
        ("p1", "read", "f1", ".env"),
    ]
    assert all(line.time.tzinfo is not None for line in computer.log)

    def broken(_: FileAccess) -> None:
        """Fail to write.

        Raises:
            OSError: Always.
        """
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        ProjectFiles(lambda: computer.folders, broken).read("p1", "f1", "README.md")


def test_a_file_that_the_user_may_not_read(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone learns that the computer could not open it."""

    def denied(_folder: int, name: str) -> int:
        """Refuse the open as the system does.

        Args:
            _folder: The open folder.
            name: The name of the file.

        Raises:
            PermissionError: Always.
        """
        raise PermissionError(13, "Permission denied", name)

    monkeypatch.setattr(files_module, "open_file", denied)
    assert _refusal(lambda: computer.read("README.md")) == "unreadable"


def test_a_missing_file_or_folder(computer: Computer) -> None:
    """A path that is not there, a folder as a file, and a file as a folder."""
    assert _refused_everywhere(computer, "none.txt") == {"not_found"}
    assert _refused_everywhere(computer, "src/none/a.txt") == {"not_found"}
    assert _refusal(lambda: computer.read("src")) == "not_found"
    assert _refusal(lambda: computer.names("README.md")) == "not_found"


@on_windows
def test_windows_refuses_a_junction(computer: Computer, tmp_path: Path) -> None:
    """A junction needs no admin right, so a program of the project can make one."""
    make_junction(computer.root / "door", tmp_path / "outside")
    assert _refused_everywhere(computer, "door/secret.txt") == {"private"}
    assert "door" not in computer.names()
