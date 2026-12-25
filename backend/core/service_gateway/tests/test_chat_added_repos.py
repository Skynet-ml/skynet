"""Tests for a web chat with more than one repository (SKY-1409)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from core.connectors.github_repo import RepoFetchError
from core.service_gateway.agents import chat_repo
from core.service_gateway.agents.chat_environment import RepositoryConfig
from core.service_gateway.agents.chat_repo_publish import ChangeRefusedError
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, RepoChoice, SaveError
from core.service_gateway.agents.repo_browser import RepoCheckoutError
from core.service_gateway.tests.chat_repo_rig import RepoChat, git
from core.storage.models import AgentConversationModel

_LIB = "added-repos/acme__lib/repo"


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Open a chat on ``acme/shop`` with the added ``acme/lib``.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The chat.
    """
    chat = RepoChat(tmp_path, monkeypatch)
    chat.add_repository("acme/lib", {"lib.py": b"x = 1\n", "docs/b.md": b"b\n"})
    return chat


def test_each_changed_repository_gets_its_own_pull_request(chat: RepoChat) -> None:
    """Each pull request holds the edits of one repository, and one without edits has nothing to send."""
    chat.run(f"echo shop > repo/app.py; echo lib > {_LIB}/lib.py")

    shop, lib = chat.prepare(), chat.prepare(repository="ACME/lib")
    assert [chat.send(shop)["number"], chat.send(lib)["number"]] == [1, 2]

    assert [pull["repository"] for pull in chat.pulls] == ["acme/shop", "acme/lib"]
    assert [entry["path"] for entry in lib.card["files"]] == ["lib.py"]
    assert git(chat.remotes["acme/lib"], "show", f"{lib.branch}:lib.py") == "lib\n"
    assert lib.branch not in chat.branches()


def test_a_repository_without_edits_or_outside_the_chat_sends_nothing(chat: RepoChat) -> None:
    """The refusal names the repository's folder, or the repositories of the chat."""
    chat.run("cd repo && echo shop > app.py")
    with pytest.raises(ChangeRefusedError, match="In added-repos/acme__lib/: There is no change"):
        chat.prepare(repository="acme/lib")
    with pytest.raises(ChangeRefusedError, match="It holds acme/shop, acme/lib"):
        chat.prepare(repository="acme/other")
    assert chat.pulls == []


def test_edits_of_every_repository_come_back_in_a_new_sandbox(chat: RepoChat) -> None:
    """The saved edits return from the image, and also without it."""
    chat.run(f"cd {_LIB} && echo two > lib.py && rm docs/b.md && mkdir new && echo n > new/n.txt")
    for image in (True, False):
        chat.advance(IDLE_CLOSE_SECONDS)
        if not image:
            for kept in chat.snapshots.root.glob("snap-*"):
                shutil.rmtree(kept)
        downloads = chat.downloads
        assert "two" in chat.run(f"cat {_LIB}/lib.py; test ! -e {_LIB}/docs/b.md && cat {_LIB}/new/n.txt")
        assert (chat.downloads == downloads) is image


def test_a_removed_repository_leaves_the_sandbox_and_comes_back_with_its_edits(chat: RepoChat) -> None:
    """A change of the list opens a new sandbox, and no edit is lost."""
    chat.run(f"echo two > {_LIB}/lib.py; echo shop > repo/app.py")
    chat.select("dev", added={})
    result = chat.run("ls; cat repo/app.py")
    assert "added repositories changed" in result
    assert "added-repos" not in result.split("\n\n", 1)[1]
    assert "shop" in result
    chat.select("dev")
    assert "two" in chat.run(f"cat {_LIB}/lib.py")
    assert len(chat.boxes) == 3


@pytest.mark.parametrize("state", ["refused", "gone"])
def test_a_repository_that_lost_its_access_does_not_stop_the_others(chat: RepoChat, state: str) -> None:
    """The agent reads why the added one is not there, and its commands keep one sandbox."""
    chat.select("dev", added={"acme/lib": state})
    assert "it is not in this sandbox. No access to acme/lib." in chat.run("cat repo/app.py")
    assert "old" in chat.run("cat repo/app.py")
    assert len(chat.boxes) == 1


def test_an_outage_of_github_waits_and_keeps_an_open_sandbox(chat: RepoChat) -> None:
    """No sandbox opens without the added repository for a moment's failure, and an open one stays."""
    chat.select("dev", added={"acme/lib": "outage"})
    assert "No access to acme/lib." in chat.run("ls")
    assert chat.boxes == []
    chat.select("dev")
    chat.run("ls")
    chat.select("dev", added={"acme/lib": "outage"})
    assert "x = 1" in chat.run(f"cat {_LIB}/lib.py")
    assert len(chat.boxes) == 1


@pytest.mark.parametrize("permanent", [True, False])
def test_an_added_repository_that_does_not_download(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, permanent: bool
) -> None:
    """One that is too large is left out. Another failure stops the command, so that the next one tries again."""
    real = chat.choice

    def choice(repository: str, *arguments: Any) -> RepoChoice:
        """Break the download of the added repository."""
        made = real(repository, *arguments)

        def fail(_commit: str) -> bytes:
            """Refuse the download."""
            raise RepoCheckoutError("It is too large.", permanent=permanent)

        return RepoChoice(repository, "dev", "ok", commit=made.commit, fetch=fail) if "lib" in repository else made

    monkeypatch.setattr(chat, "choice", choice)
    chat.select("dev")
    result = chat.run("cat repo/app.py")
    assert "too large" in result
    assert ("old" in result) is permanent
    assert len(chat.boxes) == permanent


def test_a_failed_save_of_an_added_repository_keeps_the_selected_one(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent reads which one failed, and nothing is sent until its files are saved."""
    chat.run("true")
    assert chat.runner._copy is not None
    copy = chat.runner._copy.extras[0]
    real = copy.save

    def fail(*_: Any, **__: Any) -> None:
        """Fail as a full store does."""
        raise SaveError("The store is full.")

    monkeypatch.setattr(copy, "save", fail)
    result = chat.run(f"echo shop > repo/app.py; echo two > {_LIB}/lib.py")
    assert "acme/lib" in result
    assert "The store is full." in result
    with pytest.raises(ChangeRefusedError, match="acme/lib"):
        chat.prepare()
    monkeypatch.setattr(copy, "save", real)
    assert chat.prepare().card["files"]
    assert chat.prepare(repository="acme/lib").card["files"]


def test_a_command_cannot_reach_another_repository_through_a_link(chat: RepoChat) -> None:
    """A link in place of the folder of an added repository gives no edit of the selected one a second home."""
    chat.run("echo shop > repo/app.py; rm -rf added-repos/acme__lib; ln -s .. added-repos/acme__lib")
    with pytest.raises(ChangeRefusedError):
        chat.prepare(repository="acme/lib")


def test_the_turn_reads_the_added_repositories_of_the_chat(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each one gets its own access check, and the prompt names its folder and branch."""
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, "chat-1")
        assert row is not None
        row.extra_repositories = [
            {"repository": "acme/lib", "repo_branch": "next"},
            {"repository": "Acme/Shop", "repo_branch": None},
            {"repository": "acme/closed", "repo_branch": None},
        ]
        session.commit()

    def choice(_token: Any, username: str, repository: str, ref: str) -> RepoChoice:
        """Answer as GitHub does for one closed repository."""
        assert username == "alice"
        return RepoChoice(repository, ref, "refused" if repository == "acme/closed" else "ok")

    monkeypatch.setattr(chat_repo, "_choice", choice)
    monkeypatch.setattr(chat_repo, "chat_runner", lambda *_: chat.runner)
    runner = chat_repo.choose_chat_repo(None, chat.engine, "alice", "chat-1", ("acme/shop", "dev"))
    assert runner is chat.runner
    assert {folder: item.state for folder, item in chat.runner.repo_folders().items()} == {
        "repo": "ok",
        _LIB: "ok",
        "added-repos/acme__closed/repo": "refused",
    }
    prompt = chat_repo.chat_repo_prompt(RepositoryConfig(), runner)
    assert f"- {_LIB}/ holds acme/lib, branch next" in prompt
    assert "acme/closed, its default branch" in prompt


def test_a_repository_that_github_does_not_find_is_refused_before_the_card(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can lose the access between the save and the card."""
    chat.run(f"echo two > {_LIB}/lib.py")

    def lost(*_: Any) -> str:
        """Refuse the lookup."""
        raise RepoFetchError("GitHub could not find acme/lib.")

    monkeypatch.setattr("core.service_gateway.agents.chat_repo_publish.resolve_commit", lost)
    with pytest.raises(ChangeRefusedError, match="could not find acme/lib"):
        chat.prepare(repository="acme/lib")
