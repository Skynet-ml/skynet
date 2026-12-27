"""Tests for a plain web chat's edits in a real shell and their pull request (SKY-1403)."""

from __future__ import annotations

import asyncio
import base64
import io
import subprocess
import sys
import tarfile
import threading
import unicodedata
from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import regex

from core.api.errors import DomainError
from core.connectors import github_publish, github_repo
from core.connectors.github_repo import RepoFetchError
from core.connectors.tests.git_http import SmartHttp
from core.service_gateway.agents import chat_repo_publish, repo_browser
from core.service_gateway.agents.chat_repo_publish import (
    ChangeRefusedError,
    PreparedChange,
    prepare_change,
    prepare_for_approval,
)
from core.service_gateway.agents.chat_workspace import SavedFile, SavedWorkspace, WorkspaceStore
from core.service_gateway.tests.chat_repo_rig import TOKEN, RepoChat, git
from core.service_gateway.tests.chat_shell_box import open_holds


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give one chat.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    return RepoChat(tmp_path, monkeypatch)


def _files(change: PreparedChange) -> dict[str, tuple[str, str]]:
    """Read the file list of the card.

    Args:
        change: The prepared change.

    Returns:
        Each path's change letter and note.
    """
    return {file["path"]: (file["change"], file["note"]) for file in change.card["files"]}


def test_an_approved_edit_reaches_a_new_branch_and_a_draft_pull_request(chat: RepoChat) -> None:
    """Check the whole path: read, edit, a later turn that sees the edit, and the exact pushed files."""
    assert "print('old')" in chat.run("cat repo/app.py")
    chat.run("cd repo && echo \"print('new')\" > app.py && chmod +x run.sh && rm docs/a.md && printf 'x' > docs2")
    chat.run(
        "cd repo && mkdir -p node_modules && echo y > node_modules/x.js && echo z >> kept.log && echo c > ':(top)c.txt'"
    )
    chat.run(
        "cd repo && printf 'one\\r\\n2\\r\\n' > win.txt && echo '# שלום' > 'קובץ חדש.md' && printf '\\0\\1' > logo.bin"
    )
    chat.select("dev")
    assert "print('new')" in chat.run("cat repo/app.py")

    change = chat.prepare()

    assert chat.branches() == ["dev"]
    assert [change.card[key] for key in ("repository", "branch", "base")] == ["acme/shop", change.branch, "dev"]
    files = _files(change)
    assert files["app.py"] == ("M", "+1 -1")
    assert files["docs/a.md"] == ("D", "+0 -1")
    assert files["קובץ חדש.md"] == ("A", "+1 -0")
    assert files["logo.bin"] == ("M", "(binary)")
    assert not [path for path in files if "node_modules" in path]

    result = chat.send(change)

    assert result == {
        "url": "https://github.test/pull/1", "number": 1, "branch": change.branch, "base": "dev", "draft": True,
    }  # fmt: skip
    [pull] = chat.pulls
    sent = {key: pull[key] for key in ("head", "base", "title", "body", "draft")}
    assert sent == {"head": change.branch, "base": "dev", "title": "Fix the app", "body": "Why", "draft": True}
    assert sorted(chat.branches()) == ["dev", change.branch]
    assert git(chat.remote, "rev-parse", "dev").strip() == chat.commit
    shown = partial(git, chat.remote, "show")
    assert shown(f"{change.branch}:app.py") == "print('new')\n"
    assert shown(f"{change.branch}:win.txt") == "one\r\n2\r\n"
    assert shown(f"{change.branch}:logo.bin") == "\0\1"
    assert shown(f"{change.branch}:קובץ חדש.md") == "# שלום\n"
    tree = git(chat.remote, "-c", "core.quotePath=false", "ls-tree", "-r", change.branch)
    assert "100755" in next(line for line in tree.splitlines() if line.endswith("run.sh"))
    assert "docs/a.md" not in tree
    assert "node_modules" not in tree
    assert ":(top)c.txt" in tree
    assert "kept.log" in files


def test_nothing_leaves_without_an_approved_change(chat: RepoChat) -> None:
    """Check that the tool's own arguments send nothing, so a script or a missed gate cannot publish."""
    chat.run("echo x > repo/new.txt")

    assert "error" in chat.send(None)

    assert chat.branches() == ["dev"]
    assert chat.pulls == []


def test_an_edit_after_the_card_is_not_sent(chat: RepoChat) -> None:
    """Check that the push holds the bytes that the user approved, not the sandbox's later ones."""
    chat.run("echo shown > repo/new.txt")
    change = chat.prepare()
    chat.run("echo hidden > repo/new.txt; echo hidden > repo/other.txt")

    chat.send(change)

    assert git(chat.remote, "show", f"{change.branch}:new.txt") == "shown\n"
    assert "other.txt" not in git(chat.remote, "ls-tree", "-r", change.branch)


def test_the_token_never_enters_the_sandbox(chat: RepoChat) -> None:
    """Check every byte the box got or printed, through the read, the edit and the pull request."""
    chat.run("env; echo x > repo/new.txt")
    chat.send(chat.prepare())

    assert chat.tokens == ["alice", "alice"]
    encoded = base64.b64encode(TOKEN.encode()).decode().rstrip("=")
    assert not [text for text in chat.boxes[0].seen if TOKEN in text or encoded in text]
    held = [path for path in chat.boxes[0].root.rglob("*") if path.is_file()]
    assert not [path for path in held if TOKEN.encode() in path.read_bytes()]


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("true", "no change"),
        ("cp app.py x && echo y > app.py && cat x > app.py && rm x", "no change"),
        ("ln -s /etc/passwd link", "is a link"),
        ("rm app.py && ln -s /etc/passwd app.py", "is a link"),
        ("mkfifo pipe", "no change"),
        ("echo x > .github/workflows/ci.yml", "workflow"),
        ("rm .github/workflows/ci.yml", "workflow"),
        ("mkdir -p .GitHub/Workflows2 .gitHUB/workflowS && echo x > .gitHUB/workflowS/new.yml", "workflow"),
        ("mkdir -p .github/actions/a && echo x > .github/actions/a/run.sh", "GitHub Actions"),
        ("mkdir -p tools/a && echo x > tools/a/Action.YML", "GitHub Actions"),
        ("echo x > action.yaml", "GitHub Actions"),
        ("echo x > locked/key.txt", "protected"),
        ("sed -i.bak d ascent.toml; echo > ascent.toml; echo x > locked/new.txt", "protected"),
        ("echo x > \"$(printf 'a\\342\\200\\256b')\"", "cannot send"),
        ("echo x > \"$(printf 'a\\342\\200\\213b')\"", "cannot send"),
        ("echo x > \"$(printf 'a\\342\\200\\250b')\"", "cannot send"),
        ("echo x > 'a\\b'", "cannot send"),
        ("echo x > \"$(printf 'a\\nb')\"", "cannot send"),
        ("echo x > model.big", "Git LFS"),
        ("for i in $(seq 1 301); do echo $i > f$i; done", "301 files"),
        ("head -c 9000000 /dev/zero > large", "8 MB"),
        ("cd .. && rm -rf repo", "workflow"),
        ("cd .. && mv repo real && ln -s real repo", "workflow"),
    ],
)
def test_unsafe_or_empty_changes_are_refused_before_the_card(chat: RepoChat, command: str, reason: str) -> None:
    """Check that no such change gets an approval card, and that the reason is clear."""
    chat.run(f"cd repo && {command}")

    with pytest.raises(ChangeRefusedError, match=reason):
        chat.prepare()


def test_the_card_shows_the_text_diff_and_the_mode_changes(chat: RepoChat) -> None:
    """Check that the user reads the changed lines, a changed mode, and a new executable file."""
    chat.run("cd repo && echo \"print('new')\" > app.py && chmod +x run.sh && echo hi > tool.sh && chmod +x tool.sh")

    change = chat.prepare()

    for line in ("-print('old')", "+print('new')", "+hi"):
        assert line in change.card["diff"].splitlines()
    assert _files(change)["run.sh"] == ("M", "+0 -0  mode 100644 \u2192 100755 (executable)")
    assert _files(change)["tool.sh"] == ("A", "+1 -0  mode 100755 (executable)")
    assert change.card["truncated"] is False


def test_the_card_shows_the_title_and_the_body_that_go_to_github(chat: RepoChat) -> None:
    """Hidden characters and other line ends show as codes, and each text is a field of its own."""
    chat.run("echo x > repo/new.txt")
    title, body = "Fix\u200b the \u202eapp", "ok\u200b\u202e<!-- hid -->\n\n\tdiff\r\u2028\u2029x"

    change = chat.prepare(title=title, body=body)

    assert change.card["title"] == "Fix\\u200b the \\u202eapp"
    assert change.card["body"] == ("ok\\u200b\\u202e<!-- hid -->\n\n\tdiff\u240d\\u2028\\u2029x")
    assert _files(change) == {"new.txt": ("A", "+1 -0")}
    assert "Fix" not in change.card["diff"]
    assert (change.title, change.body) == (title, body)
    assert chat.prepare(title="Fix", body=" ").card["body"] == ""


def test_a_long_diff_is_cut_with_every_file_still_listed(chat: RepoChat) -> None:
    """Check that a long first file cannot hide a later one from the user."""
    chat.run("cd repo && seq 1 100000 > a.txt && echo x > z.txt")

    change = chat.prepare()

    assert change.card["truncated"] is True
    assert len(change.card["diff"]) <= chat_repo_publish.MAX_SHOWN_DIFF_BYTES
    assert _files(change)["z.txt"] == ("A", "+1 -0")


def test_no_code_point_that_a_reader_cannot_see_passes() -> None:
    """Check every code point: a hidden or blank one is refused in a path and escaped in the diff, and no other is."""
    ignorable = regex.compile(r"\p{Default_Ignorable_Code_Point}")
    # Assigned as letters, marks or symbols, but drawn as empty space.
    blank = {0x2800, 0x13441, 0x13442, 0x16FE4, 0x1D159}
    wrong = []
    for number in range(sys.maxunicode + 1):
        char = chr(number)
        category = unicodedata.category(char)
        hidden = (
            number in blank
            or category[0] == "C"
            or (category[0] == "Z" and char != " ")
            or ignorable.match(char) is not None
        )
        if chat_repo_publish._odd(char) != (hidden or char == "\\"):
            wrong.append(f"path {number:x}")
        if char == "\r":
            shown = "\u240d"
        elif not hidden or char in "\n\t":
            shown = char
        else:
            shown = f"\\u{number:04x}" if number < 0x10000 else f"\\U{number:08x}"
        if chat_repo_publish._visible(char) != shown:
            wrong.append(f"diff {number:x}")

    assert wrong == []
    with pytest.raises(ChangeRefusedError, match="cannot send"):
        chat_repo_publish._check_path("src/a\u180d.py")


def test_letters_of_every_script_pass() -> None:
    """Check that Hebrew with points, Arabic, Hindi, Korean and an accent stay as they are."""
    name = "\u05e9\u05c1\u05b8\u05dc\u05d5\u05b9\u05dd \u0645\u0631\u062d\u0628\u0627 \u0939\u093f\u0928\u094d\u0926\u0940 \ud55c\uae00 e\u0301"
    chat_repo_publish._check_path(name)
    assert chat_repo_publish._visible(name) == name


@pytest.mark.parametrize(
    "value",
    [
        '"secrets"',
        "{ a = 1 }",
        "[1]",
        '[""]',
        '["  "]',
        '["a", ["b"]]',
        '["/etc"]',
        '["../x"]',
        '["a/../../b"]',
        "true",
    ],
)
def test_a_protected_list_with_a_wrong_value_stops_the_change(value: str) -> None:
    """Check that a value that is not a list of paths in the repository never counts as no protection."""
    rules = f"[paths]\nprotected = {value}\n".encode()
    with pytest.raises(ChangeRefusedError, match=r"ascent\.toml"):
        chat_repo_publish._protected_paths(rules, {"app.py"})
    with pytest.raises(ChangeRefusedError, match=r"ascent\.toml"):
        chat_repo_publish._protected_paths(b"paths = []", {"app.py"})
    assert chat_repo_publish._protected_paths(b"[paths]\n", {"app.py"}) == []


def test_invisible_text_in_the_diff_is_visible(chat: RepoChat) -> None:
    """Check that a changed line cannot reorder or hide its text on the card, and that Hebrew stays."""
    chat.run("cd repo && printf 'a\\342\\200\\256b \\033[8m שלום\\r\\n' > new.txt")

    assert "+a\\u202eb \\u001b[8m שלום\u240d" in chat.prepare().card["diff"]


def test_large_files_of_the_commit_are_refused_before_they_are_read(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the size limit of the old side: a deleted large file never fills the backend's memory."""
    monkeypatch.setattr(chat_repo_publish, "MAX_CHANGE_BYTES", 200)
    chat.run("rm repo/logo.bin")

    with pytest.raises(ChangeRefusedError, match="changed files hold more than"):
        chat.prepare()


def test_large_rule_files_are_refused(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the commit's own .gitignore and .gitattributes files count too."""
    monkeypatch.setattr(chat_repo_publish, "MAX_CHANGE_BYTES", 10)
    chat.run("echo x > repo/new.txt")

    with pytest.raises(ChangeRefusedError, match="hold more than"):
        chat.prepare()


def test_gits_own_output_has_a_limit(tmp_path: Path) -> None:
    """Check that a large answer of git is refused, not held in memory."""
    git(tmp_path, "init", "--quiet")
    (tmp_path / "a").write_bytes(b"x" * 5000)
    git(tmp_path, "add", "a")

    with pytest.raises(ChangeRefusedError, match="too large"):
        chat_repo_publish._git(tmp_path, "show", ":a", limit=1000)
    assert chat_repo_publish._git(tmp_path, "show", ":a", limit=1000, cut=True) == b"x" * 1001


def test_a_constraints_file_that_skynet_cannot_read_protects_everything_else(chat: RepoChat) -> None:
    """Check that broken rules stop a change, except the change that repairs them."""
    with pytest.raises(ChangeRefusedError, match=r"ascent\.toml"):
        chat_repo_publish._protected_paths(b"[paths", {"app.py", "ascent.toml"})
    assert chat_repo_publish._protected_paths(b"[paths", {"ascent.toml"}) == []
    assert chat_repo_publish._protected_paths(b'[paths]\nprotected = ["./a/", "b"]', {"x"}) == ["a", "b"]


def test_a_nested_git_folder_is_left_out(chat: RepoChat) -> None:
    """Check that a repository the agent made inside the copy never sends its .git content."""
    chat.run(
        "mkdir -p repo/.git/hooks repo/sub/.GIT && echo x > repo/.git/hooks/pre-push && echo y > repo/sub/.GIT/config"
    )
    chat.run("echo x > repo/new.txt")

    assert _files(chat.prepare()) == {"new.txt": ("A", "+1 -0")}


def test_a_folder_can_replace_a_file_and_a_file_a_folder(chat: RepoChat) -> None:
    """Check a path that changes its kind."""
    chat.run("cd repo && rm app.py && mkdir app.py && echo x > app.py/main.py && rm -r docs && echo y > docs")

    change = chat.prepare()
    chat.send(change)

    assert git(chat.remote, "show", f"{change.branch}:app.py/main.py") == "x\n"
    assert git(chat.remote, "show", f"{change.branch}:docs") == "y\n"


@pytest.mark.parametrize("path", ["repo/../outside", "/etc/outside", "repo/.git/config", "repo/a//b"])
def test_a_forged_saved_path_is_never_written(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """Check that a bad path gets no card and no file on the host, also when it reached the saved state."""
    chat.run("echo x > repo/new.txt")
    tree = WorkspaceStore.tree

    def forged(store: WorkspaceStore, saved: SavedWorkspace) -> tuple[dict[str, SavedFile], dict[str, str]]:
        """Add the bad path to the saved files.

        Args:
            store: The store.
            saved: The saved workspace.

        Returns:
            The files and folders.
        """
        files, dirs = tree(store, saved)
        return {**files, path: files["repo/new.txt"]}, dirs

    monkeypatch.setattr(WorkspaceStore, "tree", forged)
    written: list[str] = []
    write = chat_repo_publish._write
    monkeypatch.setattr(
        chat_repo_publish, "_write", lambda root, files, runs: (written.extend(files), write(root, files, runs))
    )

    if path == "/etc/outside":
        # Only files under repo/ are part of the change.
        assert list(_files(chat.prepare())) == ["new.txt"]
    else:
        with pytest.raises(ChangeRefusedError):
            chat.prepare()
    assert not [name for name in written if name not in {"new.txt", ".gitignore", ".gitattributes"}]


@pytest.mark.parametrize(
    ("deleted", "gone"),
    [
        # The repository has its own entry with the name of the workspace's folder.
        (("repo/repo",), {"repo/a.txt"}),
        (("repo/repo/a.txt",), {"repo/a.txt"}),
        # Paths beside the workspace's folder are not in the repository.
        (("repo/b.txt", "app.py", "docs", "attachments/app.py"), {"b.txt"}),
        (("repo",), {"app.py", "b.txt", "docs/a.md", "repo/a.txt"}),
    ],
)
def test_a_deletion_removes_only_its_own_path(chat: RepoChat, deleted: tuple[str, ...], gone: set[str]) -> None:
    """Check that no deleted path is read as another one, or as the whole repository."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name in ("app.py", "b.txt", "docs/a.md", "repo/a.txt"):
            member = tarfile.TarInfo(name)
            member.size = 2
            tar.addfile(member, io.BytesIO(b"x\n"))
    saved = SavedWorkspace(id="w", repository="acme/shop", ref="dev", commit=chat.commit, deleted=deleted)

    patch, _ = chat_repo_publish._compare(chat.store, saved, buffer.getvalue(), [])

    assert {line.split(" b/", 1)[1] for line in patch.splitlines() if line.startswith("diff --git ")} == gone


def test_edits_leave_after_their_sandbox_is_lost(chat: RepoChat) -> None:
    """Check that the change comes from the saved files, so a lost sandbox takes nothing away and none opens."""
    chat.run("echo x > repo/new.txt && rm repo/docs/a.md")
    chat.boxes[0].lost = True

    change = chat.prepare()
    chat.send(change)

    assert git(chat.remote, "show", f"{change.branch}:new.txt") == "x\n"
    assert "docs/a.md" not in git(chat.remote, "ls-tree", "-r", change.branch)
    assert len(chat.boxes) == 1


def test_a_sandbox_that_dies_while_the_branch_is_made_changes_nothing(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the push and the pull request go on, and that the next command sees the edits in a new sandbox."""
    chat.run("echo x > repo/new.txt")
    change = chat.prepare()
    push = chat_repo_publish.push_edits

    def dying_push(*args: Any, **kwargs: Any) -> Any:
        """Lose the sandbox just before the push.

        Returns:
            The push's result.
        """
        chat.boxes[0].lost = True
        return push(*args, **kwargs)

    monkeypatch.setattr(chat_repo_publish, "push_edits", dying_push)

    assert chat.send(change)["url"]

    assert len(chat.pulls) == 1
    assert "\nx\n" in "\n" + chat.run("cat repo/new.txt")
    assert len(chat.boxes) == 2


def test_a_chat_with_no_edits_has_nothing_to_send(chat: RepoChat) -> None:
    """Check the text before the first command, and that another chat or user reads nothing."""
    with pytest.raises(ChangeRefusedError, match="holds no edits"):
        chat.prepare()
    chat.run("echo x > repo/new.txt")
    with pytest.raises(ChangeRefusedError, match="holds no edits"):
        prepare_change(chat.engine, "alice", "chat-2", {"title": "T"})
    with pytest.raises(ChangeRefusedError, match="holds no edits"):
        prepare_change(chat.engine, "mallory", "chat-1", {"title": "T"})


def test_edits_that_cannot_be_saved_are_not_sent(chat: RepoChat) -> None:
    """Check that the card never shows an older state than the sandbox holds."""
    chat.run("echo x > repo/new.txt")
    chat.objects.down = True
    chat.run("echo y > repo/new.txt")

    with pytest.raises(ChangeRefusedError, match="could not be saved"):
        chat.prepare()


@pytest.mark.parametrize("path", ["repo/app.py", "repo/docs", "repo/new.txt"])
def test_an_unreadable_path_stops_the_card(chat: RepoChat, path: str) -> None:
    """Check that the pull request never shows an old version, a delete or a gap for a path that no save can read."""
    chat.run("echo x > repo/new.txt; echo y > repo/other.txt")
    note = chat.run(f"chmod 000 {path}; echo z >> repo/other.txt")
    assert path in note
    assert "permissions" in note

    with pytest.raises(ChangeRefusedError, match="permissions") as caught:
        chat.prepare()

    assert path in str(caught.value)
    assert path not in chat.run("true")
    chat.run(f"chmod 755 {path}")
    assert "other.txt" in _files(chat.prepare())


def test_an_unreadable_path_outside_the_repository_does_not_stop_the_card(chat: RepoChat) -> None:
    """Check that only the repository's own paths count for the pull request."""
    chat.run("echo x > repo/new.txt; echo y > private; chmod 000 private")
    assert "new.txt" in _files(chat.prepare())


def test_another_selected_branch_does_not_send_the_old_edits(chat: RepoChat) -> None:
    """Check that edits of one branch never go to a pull request into another one."""
    chat.run("echo x > repo/new.txt")
    chat.select("main")

    with pytest.raises(ChangeRefusedError, match="holds no edits"):
        chat.prepare()


def test_a_revoked_connection_sends_nothing(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the token again after the approval: a disconnect while the card waits stops the push."""
    chat.run("echo x > repo/new.txt")
    change = chat.prepare()

    def revoked(*_args: Any) -> str:
        """Answer that the link is gone.

        Raises:
            RepoFetchError: Always.
        """
        raise RepoFetchError("GitHub is not connected.")

    monkeypatch.setattr(chat_repo_publish, "github_token", revoked)

    assert chat.send(change) == {"error": "GitHub is not connected."}
    with pytest.raises(ChangeRefusedError, match="not connected"):
        chat.prepare()
    assert chat.branches() == ["dev"]


def test_a_change_that_does_not_apply_is_told_in_the_words_of_a_chat(chat: RepoChat) -> None:
    """The shared push speaks of a run's best version, which a chat does not have."""
    chat.run("echo x > repo/new.txt")
    change = chat.prepare()
    stale = "diff --git a/gone.txt b/gone.txt\n--- a/gone.txt\n+++ b/gone.txt\n@@ -1 +1 @@\n-x\n+y\n"

    sent = chat.send(replace(change, patch=stale))

    assert sent == {"error": "The change does not apply to the commit it started from."}
    assert chat.branches() == ["dev"]


def test_the_default_branch_is_the_base_when_none_is_selected(chat: RepoChat) -> None:
    """Check that the pull request goes into the default branch, and the push never does."""
    chat.select("")
    chat.run("echo x > repo/new.txt")

    change = chat.prepare()

    assert change.base == "dev"
    assert change.branch.startswith("skynet/chat-")


@pytest.mark.parametrize("title", ["", "  \n ", "x" * 201])
def test_a_bad_title_is_refused(chat: RepoChat, title: str) -> None:
    """Check the title's limits."""
    chat.run("echo x > repo/new.txt")
    with pytest.raises(ChangeRefusedError, match="title"):
        chat.prepare(title=title)


@pytest.mark.parametrize("char", ["\0", "\x1b", "\ud800"], ids=["nul", "escape", "surrogate"])
@pytest.mark.parametrize("field", ["title", "body"])
def test_text_that_git_or_github_cannot_take_gets_no_card(chat: RepoChat, field: str, char: str) -> None:
    """The user must not approve a title or body that then fails or arrives changed (WC-d-2)."""
    chat.run("echo x > repo/new.txt")
    with pytest.raises(ChangeRefusedError, match=f"The {field} holds a control character"):
        chat.prepare(**{field: f"a{char}b"})


def test_a_title_that_nobody_can_see_gets_no_card(chat: RepoChat) -> None:
    """A title of invisible characters only is no title."""
    chat.run("echo x > repo/new.txt")
    with pytest.raises(ChangeRefusedError, match="title"):
        chat.prepare(title="\u200b\u2060")


def test_a_base_that_is_not_a_branch_gets_no_card(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub finds a commit for a tag too, but it opens no pull request into one (WC-d-2)."""
    chat.run("echo x > repo/new.txt")

    def resolve(_token: str, _repository: str, ref: str) -> str:
        """Know ``dev`` only as a tag.

        Args:
            ref: The commit reference.

        Returns:
            The commit.

        Raises:
            RepoFetchError: For the branch.
        """
        if ref == "heads/dev":
            raise RepoFetchError("GitHub could not find acme/shop at 'heads/dev'.")
        return chat.commit

    monkeypatch.setattr(chat_repo_publish, "resolve_commit", resolve)
    with pytest.raises(ChangeRefusedError, match="heads/dev"):
        chat.prepare()


@pytest.mark.parametrize("edits", ["same edits", "other edits"])
@pytest.mark.parametrize(
    "text",
    [{}, {"title": "Second title"}, {"body": "Second body"}, {"title": "Second title", "body": "Second body"}],
    ids=["same text", "other title", "other body", "other title and body"],
)
@pytest.mark.parametrize(
    "state", ["absent", "branch only", "open", "closed", "closed, no branch", "merged", "squashed, no branch"]
)
def test_github_gets_what_the_card_showed(chat: RepoChat, state: str, text: dict[str, str], edits: str) -> None:
    """After an earlier call in each state, an approved card arrives whole, or no card opens (WC-d-1)."""
    chat.run("echo one > repo/new.txt")
    if state != "absent":
        chat.pulls_down = state == "branch only"
        first = chat.prepare()
        sent = chat.send(first)
        assert ("error" in sent) == chat.pulls_down
        chat.pulls_down = False
        if state not in ("branch only", "open"):
            chat.pulls[0]["state"] = "closed"
        tree = f"{first.branch}^{{tree}}"
        parents = {"merged": ["-p", "dev", "-p", first.branch], "squashed, no branch": ["-p", "dev"]}.get(state)
        if parents:
            merge = git(chat.remote, "commit-tree", tree, *parents, "-m", "Merge").strip()
            git(chat.remote, "update-ref", "refs/heads/dev", merge)
        if state.endswith("no branch"):
            git(chat.remote, "update-ref", "-d", f"refs/heads/{first.branch}")
    if edits == "other edits":
        chat.run("echo two > repo/new.txt")
    pulls = [dict(pull) for pull in chat.pulls]
    refs = set(git(chat.remote, "show-ref", "--heads").splitlines())
    repeated = not text and edits == "same edits"

    if repeated and state == "open":
        with pytest.raises(ChangeRefusedError, match=r"already in the open pull request https://github\.test/pull/1"):
            chat.prepare()
        assert chat.pulls == pulls
        return
    change = chat.prepare(**text)
    result = chat.send(change)

    # No branch moves, and no earlier pull request changes.
    assert refs <= set(git(chat.remote, "show-ref", "--heads").splitlines())
    assert chat.pulls[: len(pulls)] == pulls
    if repeated and state == "merged":
        assert result["error"].startswith("GitHub refused to open the pull request.")
        assert len(chat.pulls) == len(pulls)
        return
    assert len(chat.pulls) == len(pulls) + 1
    pull = chat.pulls[-1]
    assert (result["url"], result["branch"]) == (pull["html_url"], change.card["branch"])
    assert [pull[key] for key in ("title", "body", "head", "base")] == [
        change.card[key] for key in ("title", "body", "branch", "base")
    ]
    assert (pull["title"], pull["body"]) == (text.get("title", "Fix the app"), text.get("body", "Why"))
    assert git(chat.remote, "log", "-1", "--format=%B", change.branch).strip() == change.card["title"]
    content = "one\n" if edits == "same edits" else "two\n"
    assert git(chat.remote, "show", f"{change.branch}:new.txt") == content


@pytest.fixture
def hosted(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> Iterator[RepoChat]:
    """Give a chat on the second commit of ``dev``, with an edit, that pushes to a loopback git server.

    Args:
        chat: The chat.
        monkeypatch: Points the push to the server.

    Yields:
        The chat.
    """
    server = SmartHttp(chat.remote.parent)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for setting in ("uploadpack.allowFilter", "http.receivepack"):
        git(chat.remote, "config", setting, "true")
    push = partial(github_publish.push_edits, remote=f"{server.url}/{chat.remote.name}")
    monkeypatch.setattr(chat_repo_publish, "push_edits", push)
    chat.commit = chat.move_branch("forward")
    chat.select("dev")
    chat.run("echo mine > repo/new.txt")
    yield chat
    server.shutdown()
    server.server_close()


_NOT_HELD = (
    "The branch 'dev' on GitHub does not hold the commit that these edits started from. A pull request would bring "
    "in commits that are not on this branch, so nothing was sent. The edits stay saved in this chat. To send them, "
    "start a new chat on this branch and ask for the same edits there."
)


@pytest.mark.parametrize("kept", [False, True], ids=["on no ref", "on an old pull request"])
@pytest.mark.parametrize("how", ["amend", "back", "new root"])
def test_a_rewritten_branch_gets_no_card(hosted: RepoChat, how: str, kept: bool) -> None:
    """The push would fail after the approval, or bring removed commits back (WC-f-1)."""
    if kept:
        git(hosted.remote, "update-ref", "refs/pull/1/head", hosted.commit)
    hosted.move_branch(how)

    with pytest.raises(ChangeRefusedError) as refused:
        hosted.prepare()

    assert str(refused.value) == _NOT_HELD
    assert hosted.branches() == ["dev"]


@pytest.mark.parametrize("kept", [False, True], ids=["on no ref", "on an old pull request"])
@pytest.mark.parametrize("how", ["amend", "back", "new root"])
def test_a_branch_rewritten_after_the_approval_gets_no_push(hosted: RepoChat, how: str, kept: bool) -> None:
    """The card can wait for a long time, and GitHub can accept a push of removed commits."""
    if kept:
        git(hosted.remote, "update-ref", "refs/pull/1/head", hosted.commit)
    change = hosted.prepare()
    hosted.move_branch(how)

    assert hosted.send(change) == {"error": _NOT_HELD}
    assert (hosted.branches(), hosted.pulls) == (["dev"], [])


@pytest.mark.parametrize("held", [False, True], ids=["without the commit", "with the commit"])
def test_another_default_branch_is_not_called_a_rewrite(hosted: RepoChat, held: bool) -> None:
    """The owner makes another branch the default, and nobody removed a commit (WC-g-1)."""
    hosted.select("")
    hosted.run("echo mine > repo/new.txt")
    git(hosted.remote, "update-ref", "refs/heads/develop", hosted.commit if held else f"{hosted.commit}~1")
    hosted.default_branch = "develop"

    if held:
        assert hosted.prepare().base == "develop"
        return
    with pytest.raises(ChangeRefusedError) as refused:
        hosted.prepare()

    assert str(refused.value) == _NOT_HELD.replace("'dev'", "'develop'")


def test_a_branch_rewritten_during_the_push_gives_the_same_error(
    hosted: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check passes, and then git itself refuses the push."""
    change = hosted.prepare()
    push = chat_repo_publish.push_edits

    def late(*args: Any) -> str:
        """Rewrite the branch just before the push.

        Args:
            *args: The push's arguments.

        Returns:
            The pushed commit.
        """
        hosted.move_branch("amend")
        return push(*args)

    monkeypatch.setattr(chat_repo_publish, "push_edits", late)

    assert hosted.send(change) == {"error": _NOT_HELD}
    assert (hosted.branches(), hosted.pulls) == (["dev"], [])


def test_the_advice_for_a_rewritten_branch_works(hosted: RepoChat) -> None:
    """The old chat keeps its edits, also in a new sandbox, and a new chat sends the same edits."""
    old = hosted.runner
    newest = hosted.move_branch("amend")
    with pytest.raises(ChangeRefusedError):
        hosted.prepare()

    hosted.start_chat("chat-2")
    hosted.run("echo mine > repo/new.txt")
    sent = hosted.send(hosted.prepare())

    assert sent["number"] == 1
    assert git(hosted.remote, "rev-parse", f"{sent['branch']}^").strip() == newest
    assert git(hosted.remote, "diff", "--name-only", "dev", sent["branch"]).split() == ["new.txt"]
    hosted.advance(3600)
    boxes = len(hosted.boxes)
    assert "mine" in str(old.exec_command("cat repo/new.txt", variables=True))
    assert len(hosted.boxes) == boxes + 1


@pytest.mark.parametrize("kept", [False, True], ids=["on no ref", "on another branch"])
def test_a_chat_on_a_fixed_commit_has_no_branch_to_rewrite(hosted: RepoChat, kept: bool) -> None:
    """The user chose the commit, so its pull request opens also when the default branch lacks it."""
    if kept:
        git(hosted.remote, "update-ref", "refs/heads/other", hosted.commit)
    hosted.move_branch("amend")
    hosted.select(hosted.commit)
    hosted.run("echo mine > repo/new.txt")

    sent = hosted.send(hosted.prepare())

    if kept:
        assert (sent["number"], sent["base"]) == (1, "dev")
    else:
        assert sent == {"error": "No branch on GitHub holds the commit that the edits started from."}


def test_a_branch_that_moved_forward_gets_its_pull_request(hosted: RepoChat) -> None:
    """New commits before the card and after the approval change nothing for the edits."""
    hosted.move_branch("forward")
    change = hosted.prepare()
    hosted.move_branch("forward")

    sent = hosted.send(change)

    assert (sent["number"], sent["base"]) == (1, "dev")
    assert git(hosted.remote, "rev-parse", f"{sent['branch']}^").strip() == hosted.commit


@pytest.mark.parametrize("code", ["unreachable", "provider_error"])
def test_an_unknown_answer_is_not_called_a_rewrite(hosted: RepoChat, code: str) -> None:
    """GitHub's outage says nothing about the branch."""
    change = hosted.prepare()
    hosted.move_branch("forward")
    hosted.compare_error = DomainError(f"connectors.{code}", status=502, provider="GitHub", status_code=500)
    unknown = "GitHub did not say whether the branch 'dev' holds the commit of these edits. Try again later."

    with pytest.raises(ChangeRefusedError) as refused:
        hosted.prepare()

    assert str(refused.value) == unknown
    assert hosted.send(change) == {"error": unknown}
    assert (hosted.branches(), hosted.pulls) == (["dev"], [])


def test_a_missing_comparison_of_a_lost_commit_is_not_called_a_rewrite(
    hosted: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub also answers 404 when it cannot find a commit, or when the user's access is gone."""
    change = hosted.prepare()
    hosted.move_branch("forward")
    hosted.compare_error = DomainError("connectors.not_found", status=404, provider="GitHub")
    known = chat_repo_publish.resolve_commit

    def resolve(token: str, repository: str, ref: str) -> str:
        """Find each commit but the one of the edits.

        Args:
            token: The token.
            repository: The repository.
            ref: The commit reference.

        Returns:
            The commit.

        Raises:
            RepoFetchError: For the commit of the edits.
        """
        if ref == hosted.commit:
            raise RepoFetchError("GitHub could not find it.")
        return known(token, repository, ref)

    monkeypatch.setattr(chat_repo_publish, "resolve_commit", resolve)

    assert hosted.send(change) == {"error": "GitHub could not find it."}


def test_one_card_approved_twice_opens_one_pull_request(chat: RepoChat) -> None:
    """Two calls with the same change can both pass the check before the first one is sent."""
    chat.run("echo x > repo/new.txt")
    change = chat.prepare()

    assert chat.send(change) == chat.send(change)

    assert len(chat.pulls) == 1


def test_an_unknown_failure_is_a_clear_refusal() -> None:
    """Check that an unexpected failure shows no detail and opens no card."""

    def broken(_arguments: dict[str, Any]) -> Any:
        """Fail with a text that must stay private.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(TOKEN)

    text = asyncio.run(prepare_for_approval(broken, {}))

    assert text == "Skynet could not prepare the pull request, so nothing was sent. Try again."
    assert "holds no edits" in str(asyncio.run(prepare_for_approval(None, {})))


@pytest.fixture
def odd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Open a chat on a commit that GitHub's archive does not hold in full.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    return RepoChat(tmp_path, monkeypatch, odd=True)


@pytest.mark.parametrize(
    ("command", "path"),
    [
        ("mkdir -p sub; echo a > sub/x", "sub"),
        ("rm -rf sub; echo a > sub", "sub"),
        ("echo mine > hid.txt", "hid.txt"),
        ("mkdir hid.txt; echo mine > hid.txt/x", "hid.txt"),
        ("echo more >> subst.txt", "subst.txt"),
        ("rm subst.txt", "subst.txt"),
    ],
)
def test_a_change_that_cannot_reach_the_commit_gets_no_card(odd: RepoChat, command: str, path: str) -> None:
    """A path that the copy lacks or holds with other bytes is refused before the card, by name (WC-a-6)."""
    odd.run(f"cd repo && {command}")
    with pytest.raises(chat_repo_publish.ChangeRefusedError, match=f"'{path}'"):
        odd.prepare()
    assert odd.branches() == ["dev"]


@pytest.mark.parametrize("command", ["rm flink", "ln -sfn app.py out", "rm link; mkdir link; echo a > link/x"])
def test_a_changed_link_gets_no_card(odd: RepoChat, command: str) -> None:
    """A tracked link that the edits remove or replace is refused by name."""
    odd.run(f"cd repo && {command}")
    with pytest.raises(chat_repo_publish.ChangeRefusedError, match=r"'(flink|out|link)' is a link"):
        odd.prepare()


def test_the_copy_holds_the_links_of_the_commit(odd: RepoChat) -> None:
    """The tracked links are in the copy and in a restored one, and an edit through a link changes its target."""
    shown = odd.run("cd repo && readlink flink link out && echo new > flink && echo b > link/b.md")
    assert "app.py\ndocs\n/etc/hosts" in shown
    odd.boxes[-1].lost = True
    odd.snapshots.fails = True
    assert "app.py\ndocs\n/etc/hosts" in odd.run("cd repo && readlink flink link out")
    change = odd.prepare()
    assert "url" in odd.send(change)
    raw = git(odd.remote, "diff", "--name-status", odd.commit, change.branch)
    assert raw.splitlines() == ["M\tapp.py", "A\tdocs/b.md"]


def test_a_full_copy_has_no_note(chat: RepoChat) -> None:
    """A copy that holds the whole commit names no path."""
    assert "not complete" not in chat.run("true")


def test_the_agent_reads_which_paths_the_copy_lacks(odd: RepoChat) -> None:
    """The first command names the paths that no pull request can change, once."""
    shown = odd.run("true")
    assert "hid.txt, sub, subst.txt" in shown
    assert "hid.txt" not in odd.run("true")


def test_a_commit_that_cannot_be_checked_gets_no_card(odd: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's outage during the check opens no copy with a false claim and no card, but commands still run."""

    def fail(*_args: Any, **_kwargs: Any) -> dict[str, tuple[str, str]]:
        """Fail like GitHub.

        Raises:
            RepoFetchError: Always.
        """
        raise RepoFetchError("git fetch failed: no answer")

    monkeypatch.setattr(repo_browser, "commit_files", fail)
    assert "code 0" in odd.run("cd repo && echo new > app.py")
    with pytest.raises(chat_repo_publish.ChangeRefusedError, match="no answer"):
        odd.prepare()


def test_every_git_process_on_the_users_data_has_limits(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check each git command from the first copy to the pull request, so a new one cannot skip the limits (WC-c-1)."""
    commands: list[list[str]] = []
    turns: list[set[str]] = []
    popen = subprocess.Popen

    class Recorder(popen):  # type: ignore[type-arg, valid-type, misc]
        """Keep each command that starts."""

        def __init__(self, command: Any, *arguments: Any, **options: Any) -> None:
            """Record and start.

            Args:
                command: The command.
                *arguments: Other arguments.
                **options: Other options.
            """
            # The test's own GitHub runs git in the remote, and it is not a part of the server.
            if options.get("cwd") not in (None, chat.remote) and "box-" not in str(options["cwd"]):
                commands.append([str(part) for part in command])
                turns.append(set(github_repo._GIT_TURNS))
            super().__init__(command, *arguments, **options)

    monkeypatch.setattr(subprocess, "Popen", Recorder)
    chat.run("echo x > repo/new.txt")
    change = chat.prepare()
    opened = len(commands)
    monkeypatch.setattr(
        chat_repo_publish,
        "open_pull_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RepoFetchError("stop here")),
    )
    assert "stop here" in chat.send(change)["error"]

    used = " ".join(" ".join(command) for command in commands)
    for name in ("fetch", "ls-tree", "check-ignore", "write-tree", "diff", "read-tree", "apply", "commit-tree", "push"):
        assert f" {name} " in f"{used} ", name
    assert len(commands) > opened > 0
    # Without the turn, two chats of one user could hold every git slot of the server (WC-e-2).
    assert all(turn == {"alice"} for turn in turns)
    for command in commands:
        assert command[:2] == ["/bin/sh", "-c"], command
        assert "ulimit -f" in command[2]
        assert ("ulimit -v" in command[2]) == (sys.platform == "linux")


def test_slow_ignore_rules_stop_before_other_users_give_up(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user's own rules can make git work for hours before any approval, so the time is short and the error clear."""
    assert chat_repo_publish._READ_SECONDS < github_repo._LIMITED_GIT_WAIT_SECONDS
    chat.run(f"cd repo && yes '{'*a' * 20}b' | head -n 40000 > .gitignore")
    chat.run(f"cd repo && for n in $(seq 200); do echo x > {'a' * 200}$n; done")
    with monkeypatch.context() as patch:
        patch.setattr(chat_repo_publish, "_READ_SECONDS", 1)
        with pytest.raises(ChangeRefusedError, match=r"took too long.*\.gitignore"):
            chat.prepare()
    chat.run("echo node_modules > repo/.gitignore")
    assert chat.prepare().card["files"]


def test_a_repository_above_gits_limits_opens_nothing(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check the clear error, and that no box, hold, charge or saved file stays and the commit is not read again."""
    monkeypatch.setattr(github_repo, "_LIMITED_GIT_FILE_BYTES", 1024)

    assert "could not be copied: The repository is too large" in chat.run("true")
    assert "could not be copied: The repository is too large" in chat.run("true")

    assert chat.downloads == 1
    assert chat.boxes == []
    assert open_holds(chat.engine) == 0
    assert chat.charges == []
    assert not [path for path in (tmp_path / "objects").rglob("*") if path.is_file()]


def test_a_repository_above_gits_limits_gets_no_card(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the check before the card has the same limits, and that the edits stay."""
    chat.run("echo x > repo/new.txt")
    with monkeypatch.context() as patch:
        patch.setattr(github_repo, "_LIMITED_GIT_FILE_BYTES", 1024)
        with pytest.raises(ChangeRefusedError, match="too large"):
            chat.prepare()
    assert chat.branches() == ["dev"]
    assert chat.prepare().card["files"]


def test_a_push_above_gits_limits_changes_nothing_on_github(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the error after the approval, and that the same card works later."""
    chat.run("echo x > repo/new.txt")
    change = chat.prepare()
    with monkeypatch.context() as patch:
        patch.setattr(github_repo, "_LIMITED_GIT_FILE_BYTES", 1024)
        assert "too large" in chat.send(change)["error"]
    assert chat.branches() == ["dev"]
    assert chat.pulls == []
    assert chat.send(change)["url"]


def test_the_push_reads_only_the_files_that_the_patch_changes(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A small repository with many large files cannot fill the disk, also when the base moved on."""
    git(chat.remote, "config", "uploadpack.allowFilter", "true")
    chat.run("cd repo && echo new > app.py && rm logo.bin && chmod +x run.sh")
    change = chat.prepare()
    source = tmp_path / "source"
    (source / "app.py").write_text("moved on\n")
    git(source, "commit", "--quiet", "-am", "later")
    git(source, "push", "--quiet", chat.remote.as_uri(), "dev")
    seen: list[str] = []
    limited = github_repo.limited_git

    def watch(arguments: list[str], cwd: Path, *rest: Any, **options: Any) -> bytes:
        """List the objects that the repository has after the push.

        Args:
            arguments: The git command.
            cwd: Its folder.
            *rest: Other arguments.
            **options: Other options.

        Returns:
            Git's output.
        """
        output = limited(arguments, cwd, *rest, **options)
        if "push" in arguments:
            seen.extend(git(cwd, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").split())
            seen.extend(path.name for path in cwd.iterdir())
        return output

    monkeypatch.setattr(github_publish, "limited_git", watch)
    assert chat.send(change)["url"]

    blobs = {path: git(chat.remote, "rev-parse", f"{chat.commit}:{path}").strip() for path in ("app.py", "win.txt")}
    assert blobs["app.py"] in seen
    assert blobs["win.txt"] not in seen
    assert "app.py" not in seen
    assert git(chat.remote, "rev-parse", f"{change.branch}^").strip() == chat.commit
    raw = git(chat.remote, "diff", "--raw", "--abbrev=1", chat.commit, change.branch).splitlines()
    assert [(line.split()[0], line.split()[1], line.split("\t")[1]) for line in raw] == [
        (":100644", "100644", "app.py"),
        (":100644", "000000", "logo.bin"),
        (":100644", "100755", "run.sh"),
    ]


def test_a_patch_for_another_commit_is_not_pushed(chat: RepoChat, tmp_path: Path) -> None:
    """Check the clear error, and that nothing reaches GitHub."""
    chat.run("echo new > repo/app.py")
    change = chat.prepare()
    source = tmp_path / "source"
    (source / "app.py").write_text("moved on\n")
    git(source, "commit", "--quiet", "-am", "later")
    git(source, "push", "--quiet", chat.remote.as_uri(), "dev")
    result = chat.send(replace(change, commit=git(source, "rev-parse", "HEAD").strip()))
    assert result == {"error": "The change does not apply to the commit it started from."}
    assert chat.branches() == ["dev"]


_CI_FOLDER_NAMES = [
    ".github",
    ".circleci",
    ".buildkite",
    ".gitlab",
    ".travis",
    ".woodpecker",
    ".semaphore",
    ".teamcity",
    ".azure-pipelines",
    ".drone",
    ".forgejo",
    ".gitea",
    ".harness",
    ".tekton",
    ".builds",
]
_CI_YAML_NAMES = [
    ".travis",
    ".drone",
    "appveyor",
    ".appveyor",
    "bitbucket-pipelines",
    ".cirrus",
    ".woodpecker",
    ".gitlab-ci",
    "buildspec",
    "cloudbuild",
    "codemagic",
    "bitrise",
    "wercker",
    ".buildkite",
    "azure-pipelines",
    "azure-pipelines-release",
    "team.gitlab-ci",
    "buildspec_debug",
    "buildspec-release",
    "cloudbuild-release",
    "buildkite",
    "buildkite.release",
    ".azure-pipelines",
    ".pre-commit-config",
    "lefthook",
    ".lefthook",
    "lefthook-local",
    ".lefthook-local",
    ".vela",
    ".build",
    ".bitrise",
]
_CI_FILE_NAMES = [
    *(f"{name}.{end}" for name in _CI_YAML_NAMES for end in ("yml", "yaml")),
    "Jenkinsfile",
    "Jenkinsfile.release",
    "Jenkinsfile-release",
    "Jenkinsfile_nightly.groovy",
    "Jenkinsfile-v1.2",
    "Jenkinsfile_deploy.jenkins",
    "Jenkinsfile.md",
    "azure-pipelines",
    "azure-pipelines-v1.2",
    "azure-pipelines.yml.template",
    "release.jenkinsfile",
    ".cirrus.star",
    ".drone.star",
    ".drone.jsonnet",
    ".vela.star",
    ".vela.py",
    "cloudbuild.json",
    "cloudbuild-release.json",
    "buildkite.json",
    "lefthook.toml",
    "lefthook.json",
    "lefthook.jsonc",
    ".lefthook-local.toml",
    "prek.toml",
    ".huskyrc",
    ".huskyrc.json",
]


@pytest.mark.parametrize("name", _CI_FOLDER_NAMES)
def test_a_follow_up_leaves_each_ci_folder_alone(name: str) -> None:
    """Everything in the folder counts, and so does a link or file in its place; a deeper folder does not."""
    for path in (f"{name}/a/run.sh", f"{name.upper()}/x", name):
        assert chat_repo_publish._is_ci_file(path), path
    for path in (f"docs/{name}/x", f"{name}-notes/x", f"{name}.md"):
        assert not chat_repo_publish._is_ci_file(path), path


@pytest.mark.parametrize("name", _CI_FILE_NAMES)
def test_a_follow_up_leaves_each_ci_file_alone_at_any_depth(name: str) -> None:
    """A CI service can point to a file in a folder, and some file systems ignore the letter case."""
    for path in (name, f"build/ci/{name}", f"Build/{name.upper()}"):
        assert chat_repo_publish._is_ci_file(path), path


@pytest.mark.parametrize("name", [".husky", ".githooks"])
def test_a_follow_up_leaves_each_folder_of_git_hooks_alone_at_any_depth(name: str) -> None:
    """A repository with many packages often has the hooks in one of them."""
    for path in (name, f"{name}/pre-commit", f"frontend/{name}/pre-commit", f"a/b/{name.upper()}/_/x"):
        assert chat_repo_publish._is_ci_file(path), path
    for path in (f"docs/{name}.md", f"docs/{name[1:]}/x", f"{name}-notes/x"):
        assert not chat_repo_publish._is_ci_file(path), path


def test_a_ci_folder_with_no_leading_dot_counts_only_with_its_file() -> None:
    """Buildkite also reads ``buildkite/pipeline.yml``; other files of such a folder are ordinary ones."""
    for path in ("buildkite/pipeline.yml", "buildkite/pipeline.json", "packages/a/buildkite/pipeline.yaml"):
        assert chat_repo_publish._is_ci_file(path), path
    for path in ("buildkite/notes.md", "src/pipeline.yml", "pipeline.yml"):
        assert not chat_repo_publish._is_ci_file(path), path


def test_a_ci_name_with_a_letter_that_folds_to_ascii_counts() -> None:
    """The Kelvin sign and the long s are another spelling of k and s for case folding and normalisation."""
    assert chat_repo_publish._is_ci_file(".build\u212aite/pipeline.yml")
    assert chat_repo_publish._is_ci_file("ci/Jenkin\u017ffile")


@pytest.mark.parametrize(
    "path",
    [
        "docs/jenkins.md",
        "travis.yml",
        "docs/buildspec.md",
        "my-cloudbuild.yml",
        "ci/test.sh",
        "package.json",
        "hooks.husky",
        "docs/husky.md",
        "docs/lefthook.md",
        "docs/buildkite.md",
        "src/buildspec_parser.py",
        "cloudbuilder.ts",
        "src/lefthook.ts",
        "docs/azure-pipelines.md",
        "azure-pipelines-tasks.ts",
        "src/JenkinsfileParserTest.java",
        "src/jenkinsfile_lint.py",
        "docs/build.yml",
        "builds/x.yml",
    ],
)
def test_a_follow_up_can_change_a_file_with_a_similar_name(path: str) -> None:
    """An ordinary file stays allowed, also a script that a CI file calls."""
    assert not chat_repo_publish._is_ci_file(path)
