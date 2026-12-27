"""A plain web chat with a repository copy for tests: real shells, a local git remote and fake clocks (SKY-1403)."""

from __future__ import annotations

import asyncio
import re
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import httpx
import pytest
from sqlalchemy.orm import Session

from core.api.errors import DomainError
from core.connectors import github_publish, github_repo
from core.connectors.github_repo import RepoFetchError
from core.sandbox.environment import NetworkPolicy
from core.service_gateway.agents import chat_repo_changes, chat_repo_publish, chat_workspace, repo_browser
from core.service_gateway.agents.attachment_sandbox import SandboxCommandRunner
from core.service_gateway.agents.chat_box_hold import BoxHold
from core.service_gateway.agents.chat_repo_publish import approved_change, prepare_change, pull_request_tool
from core.service_gateway.agents.chat_storage_hold import PaidSnapshots
from core.service_gateway.agents.chat_workspace import RepoChoice, WorkspaceStore
from core.service_gateway.agents.web_skills import skill_archives
from core.service_gateway.tests.chat_shell_box import (
    FolderSnapshots,
    ShellBox,
    chat_database,
    fund,
    wait_for_deletes,
    wallet_charges,
)
from core.storage.models import AgentConversationModel
from core.storage.object_store import LocalObjectStore

TOKEN = "gho_secret-test-token"


class SwitchedStore(LocalObjectStore):
    """Keep packs in a folder, and fail when a test turns it off."""

    down = False

    def get(self, key: str, offset: Any = None, length: Any = None) -> bytes:
        """Read a range.

        Args:
            key: The pack.
            offset: The start.
            length: The length.

        Returns:
            The bytes.

        Raises:
            ConnectionError: When the store is off.
        """
        if self.down:
            raise ConnectionError("no storage")
        return super().get(key, offset, length)

    def put(self, key: str, data: bytes) -> None:
        """Write a pack.

        Args:
            key: The pack.
            data: The bytes.

        Raises:
            ConnectionError: When the store is off.
        """
        if self.down:
            raise ConnectionError("no storage")
        super().put(key, data)


class FakeTimer:
    """A timer that only :meth:`RepoChat.advance` fires."""

    daemon = False
    name = "timer"

    def __init__(self, at: float, callback: Callable[[], None]) -> None:
        """Keep the time and the callback.

        Args:
            at: When it fires.
            callback: What it calls.
        """
        self.at = at
        self.callback = callback
        self.started = False

    def start(self) -> None:
        """Arm the timer."""
        self.started = True

    def cancel(self) -> None:
        """Disarm the timer."""
        self.started = False


def git(folder: Path, *arguments: str) -> str:
    """Run git for the test's own repositories.

    Args:
        folder: Where to run.
        *arguments: Arguments after ``git``.

    Returns:
        Its output.
    """
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false"]
    return subprocess.run(["git", *identity, *arguments], cwd=folder, capture_output=True, check=True).stdout.decode()


class RepoChat:
    """One plain chat with a saved copy of ``acme/shop`` in real shells, and a local stand-in for GitHub."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        odd: bool = False,
        extra: dict[str, bytes] | None = None,
    ) -> None:
        """Make the repository, the box and the fake GitHub API.

        Args:
            tmp_path: The test's folder.
            monkeypatch: Replaces the GitHub calls.
            odd: Whether the commit also has links, a submodule, and files that GitHub's archive leaves out or changes.
            extra: More files of the commit, or other content for its usual files.
        """
        source = tmp_path / "source"
        source.mkdir()
        git(source, "init", "--quiet", "-b", "dev")
        files = {
            "app.py": b"print('old')\n",
            "run.sh": b"echo hi\n",
            "docs/a.md": b"a\n",
            "logo.bin": bytes(range(256)),
            ".gitignore": b"node_modules/\n*.log\n",
            ".gitattributes": b"*.big filter=lfs\n",
            "kept.log": b"tracked\n",
            "win.txt": b"one\r\ntwo\r\n",
            ".github/workflows/ci.yml": b"on: push\n",
            "locked/key.txt": b"k\n",
            "ascent.toml": b'[paths]\nprotected = ["./locked/"]\n',
        }
        if odd:
            files[".gitattributes"] += b"hid.txt export-ignore\nsubst.txt export-subst\n"
            files |= {"hid.txt": b"hidden\n", "subst.txt": b"$Format:%H$\n"}
        for path, data in (files | (extra or {})).items():
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            (source / path).write_bytes(data)
        if odd:
            for name, target in {"flink": "app.py", "link": "docs", "out": "/etc/hosts"}.items():
                (source / name).symlink_to(target)
        git(source, "add", "--force", "--all")
        if odd:
            git(source, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub")
        git(source, "commit", "--quiet", "-m", "first")
        self.commit = git(source, "rev-parse", "HEAD").strip()
        self.remote = tmp_path / "remote.git"
        git(tmp_path, "clone", "--quiet", "--bare", str(source), str(self.remote))
        git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        # Every repository on the fake GitHub, and the added ones of the chat with their first commits.
        self.remotes = {"acme/shop": self.remote, "acme/other": self.remote}
        self.added: dict[str, str] = {}
        self.chat_id = "chat-1"
        # GitHub's error for the comparison of two commits.
        self.compare_error: DomainError | None = None
        self.default_branch = "dev"
        # The pull requests as GitHub returns them; a test closes one with its ``state``.
        self.pulls: list[dict[str, Any]] = []
        # GitHub's answer while its pull request endpoint fails.
        self.pulls_down = False
        self.pushes = 0
        self.tokens: list[str] = []
        self.boxes: list[ShellBox] = []
        # What each box was opened with, besides its snapshot.
        self.box_options: list[dict[str, Any]] = []
        self.objects = SwitchedStore(tmp_path / "objects")
        self.engine = chat_database(tmp_path)
        self.store = WorkspaceStore(self.engine, self.objects, "alice", "chat-1")
        self.snapshots = FolderSnapshots(tmp_path)
        fund(self.engine, 100_000)
        self.timers: list[FakeTimer] = []
        self.now = 1000.0
        self.downloads = 0
        # The reads of one commit's details, which carry no files.
        self.commit_reads = 0
        # GitHub hides the repositories from the user, whose token stays valid.
        self.access_lost = False
        # GitHub's answer when the tarball is above the size cap.
        self.too_large = False

        def factory(_conversation_id: str, snapshot_id: str | None = None, **options: Any) -> Any:
            """Open a new shell box.

            Args:
                snapshot_id: The image to start from.
                **options: The options of the chat's environment.

            Returns:
                The box.
            """
            self.box_options.append(options)
            image = None if snapshot_id is None else tmp_path / snapshot_id
            self.boxes.append(ShellBox(tmp_path / f"box-{len(self.boxes)}", image))
            self.boxes[-1].network_policy = options.get("network", NetworkPolicy(disabled=True))
            return self.boxes[-1]

        def timer(seconds: float, callback: Callable[[], None]) -> Any:
            """Record a timer in place of starting a thread.

            Args:
                seconds: The delay.
                callback: What it calls.

            Returns:
                The timer.
            """
            self.timers.append(FakeTimer(self.now + seconds, callback))
            return self.timers[-1]

        def download(url: str, **_kwargs: Any) -> tuple[bytes, bool]:
            """Give the tarball of the commit in the address.

            Args:
                url: GitHub's address of the archive.

            Returns:
                Its bytes, and whether it was cut at the size cap.

            Raises:
                DomainError: When the user lost the repository.
            """
            if self.access_lost:
                raise DomainError("connectors.not_found", status=404, provider="GitHub")
            self.downloads += 1
            commit = url.rsplit("/", 1)[1] if re.search(r"/[0-9a-f]{40}$", url) else self.commit
            archive = ["git", "archive", "--format=tar.gz", f"--prefix=acme-shop-{commit}/", commit]
            remote = next(path for name, path in self.remotes.items() if f"/repos/{name}/" in url)
            return subprocess.run(archive, cwd=remote, capture_output=True, check=True).stdout, self.too_large

        def token(_engine: Any, username: str) -> str:
            """Give the owner's token.

            Returns:
                The token.
            """
            self.tokens.append(username)
            return TOKEN

        def request(method: str, url: str, *, json: dict[str, Any], **_: Any) -> httpx.Response:
            """Open a pull request as GitHub does.

            Args:
                method: The HTTP method.
                url: The endpoint.
                json: The pull request's fields.

            Returns:
                GitHub's response.

            Raises:
                DomainError: During an outage, or when the head has no commit that the base lacks.
            """
            repository = url.removeprefix("https://api.github.com/repos/").removesuffix("/pulls")
            assert (method, url) == ("POST", f"https://api.github.com/repos/{repository}/pulls")
            status = 500 if self.pulls_down else 0
            if not status and not git(self.remotes[repository], "rev-list", f"{json['base']}..{json['head']}"):
                status = 422
            if status:
                raise DomainError("connectors.provider_error", status=502, provider="GitHub", status_code=status)
            number = len(self.pulls) + 1
            pull = {**json, "number": number, "state": "open", "html_url": f"https://github.test/pull/{number}"}
            pull["repository"] = repository
            self.pulls.append(pull)
            return httpx.Response(201, json=pull)

        def get_json(url: str, *, params: dict[str, str] | None = None, **_: Any) -> Any:
            """Answer the repository, a comparison and the list of pull requests as GitHub does.

            Args:
                url: The endpoint.
                params: The list's filters.

            Returns:
                GitHub's answer.

            Raises:
                DomainError: For a comparison during an outage, or of commits with no common history.
            """
            owner, name, *rest = url.removeprefix("https://api.github.com/repos/").split("/", 2)
            repository, endpoint = f"{owner}/{name}", "".join(rest)
            if endpoint.startswith("compare/"):
                pair = unquote(endpoint.removeprefix("compare/"))
                status = self._compare(repository, pair)
                shared = git(self.remotes[repository], "merge-base", *pair.split("...")).strip()
                return {"status": status, "merge_base_commit": {"sha": shared}}
            if params is None:
                assert not endpoint
                assert repository in self.remotes
                return {"default_branch": self.default_branch}
            assert endpoint == "pulls"
            return [
                pull
                for pull in self.pulls
                if (pull["repository"], pull["state"], f"acme:{pull['head']}", pull["base"])
                == (repository, params["state"], params["head"], params["base"])
            ]

        def get_commit(url: str, *, headers: dict[str, str], **_: Any) -> Any:
            """Answer the details of one commit as GitHub does.

            Args:
                url: The endpoint.
                headers: The request's headers.

            Returns:
                GitHub's answer.

            Raises:
                DomainError: When the user lost the repository.
            """
            repository, commit = url.removeprefix("https://api.github.com/repos/").split("/git/commits/")
            assert headers["Authorization"] == f"Bearer {TOKEN}"
            self.commit_reads += 1
            if self.access_lost:
                raise DomainError("connectors.not_found", status=404, provider="GitHub")
            return {"sha": git(self.remotes[repository], "rev-parse", "--verify", f"{commit}^{{commit}}").strip()}

        def open_runner(*, storage: bool = True, environment: Any = None) -> SandboxCommandRunner:
            """Make the runner of the open chat, as another backend process does.

            Args:
                storage: Whether the server can save files.
                environment: The chat's environment, or None.

            Returns:
                The runner.
            """
            store = self.store if storage else None
            return SandboxCommandRunner(
                self.chat_id,
                lambda _skip: (set(), []),
                environment_factory=factory,
                clock=lambda: self.now,
                open_store=lambda: store,
                snapshots=PaidSnapshots(self.engine, "alice", self.snapshots),
                hold=partial(BoxHold, self.engine, "alice", 2),
                timer=timer,
                environment=environment,
                load_skills=partial(skill_archives, self.engine, "alice"),
            )

        self.open_runner = open_runner
        self.runner = open_runner()
        monkeypatch.setattr(chat_workspace, "_CALL_WAIT_SECONDS", 0)
        monkeypatch.setattr(repo_browser.transport, "download", download)
        for module in (chat_repo_publish, chat_repo_changes):
            monkeypatch.setattr(
                module,
                "workspace_store",
                lambda _engine, username, cid: WorkspaceStore(self.engine, self.objects, username, cid),
            )
            monkeypatch.setattr(module, "github_token", token)
        monkeypatch.setattr(
            chat_repo_publish, "held_chat_runner", lambda cid: self.runner if cid == self.chat_id else None
        )
        monkeypatch.setattr(chat_repo_publish, "resolve_commit", self._resolve)

        def push(repository: str, *arguments: Any, **options: Any) -> str:
            """Push to the local stand-in of a repository.

            Args:
                repository: ``owner/name``.
                *arguments: The other arguments of ``push_edits``.
                **options: The options of ``push_edits``.

            Returns:
                The new commit.
            """
            remote = self.remotes[repository].as_uri()
            self.pushes += 1
            # The user approves each push, so two pushes never share a second. In one second, git gives two equal
            # changes the same commit id, and a fast test would push a commit that is already merged.
            date = f"{1_800_000_000 + 60 * self.pushes} +0000"
            with pytest.MonkeyPatch.context() as clock:
                clock.setenv("GIT_AUTHOR_DATE", date)
                clock.setenv("GIT_COMMITTER_DATE", date)
                return github_publish.push_edits(repository, *arguments, **options, remote=remote)

        def files_of(repository: str, commit: str, token: str | None) -> dict[str, tuple[str, str]]:
            """List a commit of the local stand-in of a repository.

            Args:
                repository: ``owner/name``.
                commit: The commit.
                token: The user's token.

            Returns:
                Each file's mode and object id.
            """
            return github_repo.commit_files(repository, commit, token, remote=self.remotes[repository].as_uri())

        monkeypatch.setattr(chat_repo_publish, "push_edits", push)
        for module in (repo_browser, chat_repo_changes):
            monkeypatch.setattr(module, "commit_files", files_of)
        monkeypatch.setattr(github_publish, "request", request)
        monkeypatch.setattr(github_publish, "get_json", get_json)
        monkeypatch.setattr(github_repo, "get_json", get_commit)
        self.select("dev")

    def _resolve(self, _token: str, repository: str, ref: str) -> str:
        """Find a branch or a commit as GitHub does.

        Args:
            repository: ``owner/name``.
            ref: ``heads/<branch>`` or a commit id.

        Returns:
            The commit.

        Raises:
            RepoFetchError: When the repository has none of this name.
        """
        try:
            return git(self.remotes[repository], "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
        except subprocess.CalledProcessError as error:
            raise RepoFetchError(f"GitHub could not find {repository} at '{ref}'.") from error

    def _compare(self, repository: str, pair: str) -> str:
        """Compare two commits as GitHub does.

        Args:
            repository: ``owner/name``.
            pair: ``<base>...<head>``.

        Returns:
            Where the head is.

        Raises:
            DomainError: During an outage, or when the commits have no common history.
        """
        if self.compare_error is not None:
            raise self.compare_error
        base, head = pair.split("...")
        try:
            common = git(self.remotes[repository], "merge-base", base, head).strip()
        except subprocess.CalledProcessError as error:
            raise DomainError("connectors.not_found", status=404, provider="GitHub") from error
        if base == head:
            return "identical"
        return {base: "ahead", head: "behind"}.get(common, "diverged")

    def move_branch(self, how: str) -> str:
        """Change ``dev`` on GitHub as another person does. The old commit stays readable by its id.

        Args:
            how: ``forward`` for a new commit, ``amend`` for another newest commit, ``back`` for the commit before it,
                or ``new root`` for a history with no common commit.

        Returns:
            The branch's newest commit.
        """
        source = self.remote.parent / "source"
        if how == "new root":
            root = git(source, "commit-tree", "HEAD^{tree}", "-m", "rewritten").strip()
            git(source, "reset", "--quiet", "--soft", root)
        elif how == "amend":
            git(source, "reset", "--quiet", "--soft", "HEAD~1")
            git(source, "commit", "--quiet", "--allow-empty", "-m", "rewritten")
        elif how == "back":
            git(source, "reset", "--quiet", "--hard", "HEAD~1")
        else:
            git(source, "commit", "--quiet", "--allow-empty", "-m", "later")
        git(source, "push", "--quiet", "--force", str(self.remote), "dev")
        return git(source, "rev-parse", "HEAD").strip()

    def add_repository(self, name: str, files: dict[str, bytes]) -> None:
        """Make another repository with the branch ``dev``, and add it to the chat.

        Args:
            name: ``owner/name``.
            files: Its files.
        """
        source = self.remote.parent / f"source-{len(self.remotes)}"
        source.mkdir()
        git(source, "init", "--quiet", "-b", "dev")
        for path, data in files.items():
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            (source / path).write_bytes(data)
        git(source, "add", "--all")
        git(source, "commit", "--quiet", "-m", "first")
        remote = source.with_suffix(".git")
        git(self.remote.parent, "clone", "--quiet", "--bare", str(source), str(remote))
        git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.remotes[name] = remote
        self.added[name] = git(source, "rev-parse", "HEAD").strip()
        self.select("dev")

    def start_chat(self, chat_id: str) -> None:
        """Open another chat of the same user on the newest commit of ``dev``.

        Args:
            chat_id: The new chat.
        """
        with Session(self.engine) as session:
            session.add(AgentConversationModel(id=chat_id, username="alice", title="two"))
            session.commit()
        self.chat_id = chat_id
        self.commit = git(self.remote, "rev-parse", "dev").strip()
        self.store = WorkspaceStore(self.engine, self.objects, "alice", chat_id)
        self.runner = self.open_runner()
        self.select("dev")

    def select(
        self,
        ref: str,
        repository: str = "acme/shop",
        state: Any = "ok",
        problem: str = "",
        added: dict[str, Any] | None = None,
    ) -> None:
        """Select a branch for the turn, as the agent does.

        Args:
            ref: The branch.
            repository: The repository.
            state: GitHub's answer about the user's access.
            problem: What the agent reads when the copy cannot open.
            added: GitHub's answer for each added repository; None is "ok" for all of them.
        """
        commit = self.commit if state == "ok" else ""
        states = dict.fromkeys(self.added, "ok") if added is None else added
        self.runner.set_workspace(
            self.choice(repository, ref, state, commit, problem),
            [
                self.choice(name, "dev", answer, self.added[name] if answer == "ok" else "", f"No access to {name}.")
                for name, answer in states.items()
            ],
        )

    def choice(self, repository: str, ref: str, state: Any, commit: str, problem: str) -> RepoChoice:
        """Make the choice of one repository.

        Args:
            repository: ``owner/name``.
            ref: The branch.
            state: GitHub's answer about the user's access.
            commit: The branch's newest commit.
            problem: What the agent reads when the copy cannot open.

        Returns:
            The choice.
        """

        def fetch(commit: str) -> bytes:
            """Download the commit's files.

            Args:
                commit: The commit.

            Returns:
                The archive.
            """
            return repo_browser.checkout_fetcher(lambda: TOKEN, repository, commit, links=True)()

        def gaps(commit: str, archive: bytes) -> list[str]:
            """List what the archive lacks.

            Args:
                commit: The commit.
                archive: The archive.

            Returns:
                The paths.
            """
            return repo_browser.checkout_gaps(archive, TOKEN, repository, commit, "alice")

        def read(path: str, max_bytes: int) -> dict[str, Any]:
            """Read one file of the commit as GitHub does.

            Args:
                path: The file.
                max_bytes: The size limit.

            Returns:
                Its bytes, or why there are none.
            """
            try:
                data = subprocess.run(
                    ["git", "show", f"{commit}:{path}"], cwd=self.remote, capture_output=True, check=True
                ).stdout
            except subprocess.CalledProcessError:
                return {"content": None, "size": None, "missing": True, "too_large": False}
            large = len(data) > max_bytes
            return {"content": None if large else data, "size": len(data), "missing": False, "too_large": large}

        return RepoChoice(repository, ref, state, commit=commit, fetch=fetch, gaps=gaps, problem=problem, read=read)

    def advance(self, seconds: float, *, wait: bool = True) -> None:
        """Move the clock, and call each timer when its time comes.

        Args:
            seconds: How much time passes.
            wait: Whether to wait for the image deletes that a timer starts.
        """
        end = self.now + seconds
        while due := [timer for timer in self.timers if timer.started and timer.at <= end]:
            timer = min(due, key=lambda item: item.at)
            timer.started = False
            self.now = max(self.now, timer.at)
            timer.callback()
            if wait:
                wait_for_deletes()
        self.now = end

    @property
    def charges(self) -> list[int]:
        """List what each charge took from the owner's wallet."""
        return wallet_charges(self.engine)

    @property
    def open_boxes(self) -> list[ShellBox]:
        """List the boxes that the user pays for now."""
        return [box for box in self.boxes if not box.stopped]

    def run(self, command: str) -> str:
        """Run one command as the agent does.

        Args:
            command: The shell command.

        Returns:
            What the agent reads.
        """
        result = str(self.runner.exec_command(command, variables=True))
        wait_for_deletes()
        return result

    def prepare(self, **arguments: Any) -> chat_repo_publish.PreparedChange:
        """Prepare the chat's change.

        Args:
            **arguments: Tool arguments that replace the defaults.

        Returns:
            The change.
        """
        return prepare_change(self.engine, "alice", self.chat_id, {"title": "Fix the app", "body": "Why", **arguments})

    def send(self, change: chat_repo_publish.PreparedChange | None) -> dict[str, Any]:
        """Call the tool as the approval gate does.

        Args:
            change: The approved change, or None for a call that no gate approved.

        Returns:
            The tool's result.
        """
        token = approved_change.set(change)
        try:
            return asyncio.run(cast(Any, pull_request_tool(self.engine, "alice").func)(title="Other", body="Other"))
        finally:
            approved_change.reset(token)

    def branches(self) -> list[str]:
        """List the remote's branches.

        Returns:
            Their names.
        """
        return git(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
