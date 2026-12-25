"""The changes view of a web chat: what the agent changed since the chat left its branch (SKY-1409)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from ...config import settings
from ...connectors import github_repo
from ...connectors.github_repo import RepoFetchError
from ...registry.core import ServiceRegistry
from ...service_gateway.agents import chat_repo_changes
from ...service_gateway.agents.chat_workspace import WorkspaceError, WorkspaceStore
from ...service_gateway.tests.chat_repo_rig import TOKEN, RepoChat, git
from ...storage.models import AgentConversationModel
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.chat_changes import create_chat_changes_router

MIB = 1024 * 1024


def _bind(chat: RepoChat, branch: str | None = "dev", provider: str | None = "github") -> None:
    """Bind the chat to its repository, as the composer does.

    Args:
        chat: The chat.
        branch: The selected branch, or None for the default one.
        provider: The repository host, or None to unbind.
    """
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, "chat-1")
        assert row is not None
        row.repo_provider, row.repository, row.repo_branch = provider, "acme/shop" if provider else None, branch
        session.commit()


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give a bound chat with links and long files in its repository.

    Returns:
        The chat.
    """
    lines = "".join(f"line {number}\n" for number in range(1, 41)).encode()
    long = "".join(f"row {number}\n" for number in range(900)).encode()
    chat = RepoChat(tmp_path, monkeypatch, odd=True, extra={"long.txt": lines, "rows.txt": long})
    _bind(chat)
    return chat


def _call(chat: RepoChat, username: str = "alice", held: str | None = None, **params: str) -> Any:
    """Ask the route for the changes.

    Args:
        chat: The chat.
        username: The signed-in account.
        held: The tag of the answer that the browser holds.
        **params: The query.

    Returns:
        The response.
    """
    server = FastAPI()

    @server.exception_handler(DomainError)
    async def fail(_request: Any, error: DomainError) -> Any:
        """Answer an error as the app does.

        Returns:
            The response.
        """
        return JSONResponse({"code": error.code}, status_code=error.status_code)

    server.include_router(create_chat_changes_router(job_store=SimpleNamespace(engine=chat.engine)))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=username, role="user", groups=()
    )
    return TestClient(server).get(
        "/agent/conversations/chat-1/changes", params=params, headers={"If-None-Match": held} if held else {}
    )


def _changes(chat: RepoChat, **params: str) -> dict[str, Any]:
    """Read the changes that the owner sees.

    Args:
        chat: The chat.
        **params: The query.

    Returns:
        The answer, with ``files`` by path.
    """
    response = _call(chat, **params)
    assert response.status_code == 200, response.text
    body = response.json()
    return {**body, "files": {file["path"]: file for file in body["files"]}}


def test_edited_new_deleted_and_renamed_files_show_their_lines(chat: RepoChat) -> None:
    """Check each kind of change, its line numbers and the totals, and that ignored files stay out."""
    chat.run(
        "cd repo && sed -i.bak 's/^line 20$/line twenty/' long.txt && rm long.txt.bak && rm docs/a.md && mkdir -p a/b"
        " && mv rows.txt a/b/moved.txt && echo end >> a/b/moved.txt && printf 'one\\ntwo\\n' > new.py"
        " && mkdir node_modules && echo x > node_modules/x.js && echo z > new.log && echo z >> kept.log"
    )
    changes = _changes(chat)
    files = changes["files"]
    assert {path: (file["change"], file["added"], file["removed"]) for path, file in files.items()} == {
        "a/b/moved.txt": ("renamed", 1, 0),
        "docs/a.md": ("removed", 0, 1),
        "kept.log": ("edited", 1, 0),
        "long.txt": ("edited", 1, 1),
        "new.py": ("added", 2, 0),
    }
    assert files["a/b/moved.txt"]["old_path"] == "rows.txt"
    assert files["long.txt"]["hunks"] == [
        {
            "old_start": 17,
            "new_start": 17,
            "lines": [
                " line 17",
                " line 18",
                " line 19",
                "-line 20",
                "+line twenty",
                " line 21",
                " line 22",
                " line 23",
            ],
        }
    ]
    assert files["new.py"]["hunks"] == [{"old_start": 0, "new_start": 1, "lines": ["+one", "+two"]}]
    assert (changes["file_count"], changes["added"], changes["removed"], changes["uncounted"]) == (5, 5, 2, 0)
    assert (changes["repository"], changes["branch"], changes["commit"]) == ("acme/shop", "dev", chat.commit)


def test_a_commit_in_the_sandbox_counts_as_a_change(chat: RepoChat) -> None:
    """Check that the view holds committed and uncommitted edits together."""
    chat.run(
        "cd repo && (git rev-parse HEAD || git init -q) >/dev/null 2>&1; echo a > one.txt"
        " && git add one.txt && git -c user.name=a -c user.email=a@b.c commit -qm one; echo b > two.txt"
    )
    assert set(_changes(chat)["files"]) == {"one.txt", "two.txt"}


def test_binary_files_links_and_modes_have_a_note_and_no_wrong_lines(chat: RepoChat) -> None:
    """Check a binary file, a changed link, a link in place of a file, and a new executable bit."""
    chat.run(
        "cd repo && printf '\\0\\1' > logo.bin && ln -sfn /etc/passwd flink && rm app.py && ln -s run.sh app.py"
        " && chmod +x run.sh && : > empty.txt"
    )
    files = _changes(chat)["files"]
    assert {path: (file["note"], file["added"], file["removed"]) for path, file in files.items()} == {
        "app.py": ("link", 1, 1),
        "empty.txt": (None, 0, 0),
        "flink": ("link", 1, 1),
        "logo.bin": ("binary", 0, 0),
        "run.sh": ("mode", 0, 0),
    }
    # A link shows its target's name, and never the file that it names.
    assert files["flink"]["hunks"][0]["lines"] == ["-app.py", "+/etc/passwd"]
    assert files["logo.bin"]["hunks"] == []


def test_a_large_file_a_long_file_and_a_long_line_say_what_is_missing(chat: RepoChat) -> None:
    """Check the limits of bytes, lines and characters, and a rename of a file above the limit."""
    chat.run(
        f"cd repo && head -c {MIB + 1} /dev/zero | tr '\\0' x > big.txt && seq 1 500 > many.txt"
        f" && head -c {MIB} /dev/zero | tr '\\0' y > line.txt"
    )
    changes = _changes(chat)
    files = changes["files"]
    big = files["big.txt"]
    assert (big["note"], big["added"], big["removed"], big["hunks"]) == ("too_large", None, None, [])
    assert (files["many.txt"]["added"], files["many.txt"]["cut"]) == (500, True)
    assert sum(len(hunk["lines"]) for hunk in files["many.txt"]["hunks"]) == chat_repo_changes.MAX_FILE_LINES
    assert files["line.txt"]["cut"] is True
    assert len(files["line.txt"]["hunks"][0]["lines"][0]) == chat_repo_changes.MAX_LINE_CHARS + 1
    assert (changes["file_count"], changes["added"], changes["uncounted"]) == (3, 501, 1)


def test_a_change_with_many_files_shows_the_first_ones_and_counts_all(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the limit of shown files, and of compared files."""
    chat.run("cd repo && for n in $(seq 100 160); do echo $n > f$n.txt; done")
    changes = _changes(chat)
    assert (len(changes["files"]), changes["file_count"], changes["added"]) == (50, 61, 61)
    monkeypatch.setattr(chat_repo_changes, "MAX_COMPARED_FILES", 55)
    changes = _changes(chat)
    assert (len(changes["files"]), changes["file_count"], changes["added"], changes["uncounted"]) == (50, 61, 55, 6)


def test_the_whole_change_has_a_size_limit(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the files after the limit are named without their lines."""
    monkeypatch.setattr(chat_repo_changes, "MAX_CHANGE_BYTES", 10)
    chat.run("cd repo && echo 1234567 > a.txt && echo 1234567 > b.txt")
    files = _changes(chat)["files"]
    assert (files["a.txt"]["note"], files["b.txt"]["note"]) == (None, "too_large")


def test_odd_names_and_text_cannot_mislead_the_reader(chat: RepoChat) -> None:
    """Check that hidden characters, a patch header in a file and the agent's own git rules change nothing."""
    chat.run(
        "cd repo && printf 'diff --git a/a/000001 b/b/000001\\n@@ -1 +1 @@\\n+fake\\n' > patch.txt"
        " && printf 'a\\342\\200\\256b\\n' > \"$(printf 'x\\342\\200\\256y.txt')\" && echo q > 'קובץ \"א\".md'"
        " && printf '*.txt -diff\\n' >> .gitattributes && touch \"$(printf 'two\\nlines')\""
    )
    files = _changes(chat)["files"]
    assert set(files) == {"patch.txt", "x\\u202ey.txt", 'קובץ "א".md', ".gitattributes", "two\nlines"}
    assert files["x\\u202ey.txt"]["hunks"][0]["lines"] == ["+a\\u202eb"]
    assert files["patch.txt"]["hunks"][0]["lines"] == [
        "+diff --git a/a/000001 b/b/000001",
        "+@@ -1 +1 @@",
        "++fake",
    ]


def test_the_chat_compares_with_another_branch_from_their_shared_commit(chat: RepoChat) -> None:
    """Check that the commits of the chat's branch since the shared one are in the diff, and later ones of the other not."""
    first = chat.commit
    work = chat.remote.parent / "work"
    git(work.parent, "clone", "--quiet", str(chat.remote), str(work))
    git(work, "checkout", "--quiet", "-b", "main/other")
    (work / "theirs.txt").write_text("t\n")
    git(work, "add", "--all")
    git(work, "commit", "--quiet", "-m", "theirs")
    git(work, "push", "--quiet", "origin", "main/other")
    git(work, "checkout", "--quiet", "dev")
    (work / "ours.txt").write_text("o\n")
    git(work, "add", "--all")
    git(work, "commit", "--quiet", "-m", "ours")
    git(work, "push", "--quiet", "origin", "dev")
    chat.commit = git(work, "rev-parse", "HEAD").strip()
    chat.select("dev")
    chat.run("cd repo && echo mine > mine.txt")
    assert set(_changes(chat)["files"]) == {"mine.txt"}
    changes = _changes(chat, against="main/other")
    assert (set(changes["files"]), changes["commit"]) == ({"mine.txt", "ours.txt"}, first)


def test_a_branch_that_is_gone_and_a_lost_connection_have_their_own_errors(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the answers when GitHub cannot compare or read."""
    chat.run("cd repo && echo x > x.txt")
    chat.compare_error = DomainError("connectors.not_found", status=404, provider="GitHub")
    gone = _call(chat, against="gone")
    assert (gone.status_code, gone.json()["code"]) == (409, "agent.changes.branch")

    def no_token(*_: Any) -> str:
        """Fail as a lost connection.

        Raises:
            RepoFetchError: Always.
        """
        raise RepoFetchError("Connect GitHub first.")

    monkeypatch.setattr(chat_repo_changes, "github_token", no_token)
    lost = _call(chat)
    assert (lost.status_code, lost.json()["code"]) == (409, "agent.changes.github")


def test_only_the_owner_reads_the_changes(chat: RepoChat) -> None:
    """Check that another account gets the answer of an unknown chat, and that no token is read for it."""
    chat.run("cd repo && echo x > x.txt")
    chat.tokens.clear()
    response = _call(chat, "bob")
    assert (response.status_code, response.json()["code"]) == (404, "agent.conversation.not_found")
    assert chat.tokens == []


def test_a_chat_without_edits_asks_github_for_nothing(chat: RepoChat) -> None:
    """Check a chat with no saved edit, with another branch selected, and with no repository."""
    chat.run("cat repo/app.py; echo out > ../outside.txt")
    downloads = chat.downloads
    assert _changes(chat)["file_count"] == 0
    chat.run("cd repo && echo x > x.txt")
    _bind(chat, "main")
    assert _changes(chat)["file_count"] == 0
    _bind(chat, None, None)
    assert _changes(chat) == {**_changes(chat), "repository": None, "file_count": 0}
    assert chat.downloads == downloads


def test_a_save_during_the_read_gives_the_new_state(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that one replaced file starts the read again, and that the token never enters the sandbox."""
    chat.run("cd repo && echo x > x.txt")
    objects, calls = WorkspaceStore.objects, []

    def lose_first(self: WorkspaceStore, *args: Any) -> Any:
        """Fail one time, as when a newer save removed the object.

        Returns:
            The stored objects.

        Raises:
            WorkspaceError: On the second call, which reads the files.
        """
        calls.append(args)
        if len(calls) == 6:
            raise WorkspaceError("gone")
        return objects(self, *args)

    monkeypatch.setattr(WorkspaceStore, "objects", lose_first)
    assert set(_changes(chat)["files"]) == {"x.txt"}
    assert len(calls) > 6
    assert TOKEN not in chat.run("env; cat repo/.git/config 2>/dev/null; ls -a repo")


def test_the_app_serves_the_route() -> None:
    """Check that the real app has the route, and that it needs a signed-in account."""
    with (
        patch("core.api.app.get_job_store", return_value=MagicMock()),
        patch("core.api.app.get_worker", return_value=MagicMock()),
    ):
        app = create_app(registry=ServiceRegistry())
    assert TestClient(app).get("/agent/conversations/x/changes").status_code == 401


def test_each_repository_of_the_chat_has_its_own_changes(chat: RepoChat) -> None:
    """The answer names the folder, and a repository that the chat does not hold is not found."""
    chat.add_repository("acme/lib", {"lib.py": b"x = 1\n"})
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, "chat-1")
        assert row is not None
        row.extra_repositories = [{"repository": "acme/lib", "repo_branch": "dev"}]
        session.commit()
    chat.run("echo shop > repo/app.py; echo two > added-repos/acme__lib/repo/lib.py")

    selected, lib = _changes(chat), _changes(chat, repository="Acme/lib")
    assert (selected["repository"], selected["folder"], list(selected["files"])) == ("acme/shop", "repo", ["app.py"])
    assert (lib["repository"], lib["folder"], list(lib["files"])) == (
        "acme/lib",
        "added-repos/acme__lib/repo",
        ["lib.py"],
    )
    assert _call(chat, repository="acme/other").status_code == 404
    assert _call(chat, username="bob", repository="acme/lib").status_code == 404


def _tagged(chat: RepoChat, **params: str) -> str:
    """Read the changes once, as the browser does before it holds an answer.

    Args:
        chat: The chat.
        **params: The query.

    Returns:
        The tag of the answer.
    """
    response = _call(chat, **params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-cache"
    assert response.headers["vary"] == "Authorization"
    assert "saved" not in response.json()
    return response.headers["etag"]


def test_the_same_changes_need_no_second_download(chat: RepoChat) -> None:
    """Check that a held answer costs one small GitHub read, also after a turn with no edit."""
    chat.run("cd repo && echo x > x.txt")
    tag = _tagged(chat)
    chat.run("ls repo")
    downloads = chat.downloads
    for held in (tag, f"W/{tag}", f'"other", {tag}'):
        chat.commit_reads = 0
        again = _call(chat, held=held)
        assert (again.status_code, again.content, again.headers["etag"]) == (304, b"", tag)
        assert again.headers["cache-control"] == "private, no-cache"
        assert (chat.downloads, chat.commit_reads) == (downloads, 1)


def test_a_new_save_or_another_view_gives_a_new_answer(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a new edit, a new server version, and another repository of the chat, each with an old tag."""
    chat.add_repository("acme/lib", {"lib.py": b"x = 1\n"})
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, "chat-1")
        assert row is not None
        row.extra_repositories = [{"repository": "acme/lib", "repo_branch": "dev"}]
        session.commit()
    chat.run("echo x > repo/x.txt; echo two > added-repos/acme__lib/repo/lib.py")
    first = _tagged(chat)
    lib = _call(chat, held=first, repository="acme/lib")
    assert (lib.status_code, lib.headers["etag"] != first) == (200, True)
    chat.run("echo y > repo/x.txt")
    edited = _call(chat, held=first)
    assert edited.status_code == 200
    assert edited.json()["files"][0]["hunks"][0]["lines"] == ["+y"]
    second = edited.headers["etag"]
    assert _call(chat, held=second).status_code == 304
    monkeypatch.setattr(settings, "app_git_sha", "f" * 40)
    updated = _call(chat, held=second)
    assert (updated.status_code, updated.headers["etag"] != second) == (200, True)
    # The other branch has no saved copy, so its answer is empty and has no tag.
    _bind(chat, "main")
    other = _call(chat, held=second)
    assert (other.status_code, other.json()["file_count"], "etag" in other.headers) == (200, 0, False)


def test_a_held_answer_does_not_replace_the_access_check(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a lost repository, a lost connection and another account, each with the tag of the last answer."""
    chat.run("cd repo && echo x > x.txt")
    tag = _tagged(chat)
    chat.tokens.clear()
    other = _call(chat, "bob", held=tag)
    assert (other.status_code, other.json()["code"]) == (404, "agent.conversation.not_found")
    assert chat.tokens == []

    chat.access_lost = True
    lost = _call(chat, held=tag)
    assert (lost.status_code, lost.json()) == (409, _call(chat).json())
    assert (lost.json()["code"], "etag" in lost.headers) == ("agent.changes.github", False)
    chat.access_lost = False
    assert _call(chat, held=tag).status_code == 304

    monkeypatch.setattr(chat_repo_changes, "github_token", MagicMock(side_effect=RepoFetchError("Connect GitHub.")))
    gone = _call(chat, held=tag)
    assert (gone.status_code, gone.json()["code"]) == (409, "agent.changes.github")


def test_a_failed_access_check_reads_the_files_again(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a rate limit of the small read hides no answer that the full read can give."""
    chat.run("cd repo && echo x > x.txt")
    tag, downloads = _tagged(chat), chat.downloads
    limited = DomainError("connectors.rate_limited", status=429, provider="GitHub")
    monkeypatch.setattr(github_repo, "get_json", MagicMock(side_effect=limited))
    again = _call(chat, held=tag)
    assert (again.status_code, again.headers["etag"], chat.downloads) == (200, tag, downloads + 1)


def test_an_answer_against_another_branch_has_no_tag(chat: RepoChat) -> None:
    """Check that the browser always reads a comparison with a branch that can move."""
    chat.run("cd repo && echo x > x.txt")
    tag = _tagged(chat)
    against = _call(chat, held=tag, against="dev")
    assert against.status_code == 200
    assert not {"etag", "cache-control", "vary"} & set(against.headers)
    # A branch name of only spaces is the chat's own branch.
    assert _call(chat, held=tag, against=" ").status_code == 304


def test_a_save_during_the_read_gives_the_tag_of_the_new_state(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the tag names the state that the answer shows, not the one from before the save."""
    chat.run("cd repo && echo old > x.txt")
    old, read = _tagged(chat), chat_repo_changes._read
    passes = []

    def save_first(*args: Any) -> Any:
        """Save a newer file during the first pass.

        Returns:
            What the second pass read.

        Raises:
            WorkspaceError: In the first pass.
        """
        passes.append(args)
        if len(passes) == 1:
            chat.run("cd repo && echo new > x.txt")
            raise WorkspaceError("gone")
        return read(*args)

    monkeypatch.setattr(chat_repo_changes, "_read", save_first)
    answer = _call(chat)
    assert answer.json()["files"][0]["hunks"][0]["lines"] == ["+new"]
    assert answer.headers["etag"] != old
    assert _call(chat, held=answer.headers["etag"]).status_code == 304
    assert len(passes) == 2
