"""Tests for a plain web chat's edits in a real shell and their pull request (SKY-1403)."""

from __future__ import annotations

import asyncio
import base64
import subprocess
import sys
import unicodedata
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
import regex

from core.connectors import github_publish
from core.connectors.github_publish import PublishedChange
from core.connectors.github_repo import RepoFetchError
from core.sandbox.environment import ExecResult
from core.service_gateway.agents import attachment_sandbox, chat_repo_publish, repo_browser
from core.service_gateway.agents.attachment_sandbox import ChatCheckout, SandboxCommandRunner
from core.service_gateway.agents.chat_repo_publish import (
    ChangeRefusedError,
    approved_change,
    prepare_change,
    prepare_for_approval,
    pull_request_tool,
)

TOKEN = "gho_secret-test-token"


class ShellBox:
    """Run a box's commands in a temporary folder, with no network provider."""

    def __init__(self, root: Path) -> None:
        """Use a folder as the box's home.

        Args:
            root: The folder.
        """
        self.root = root
        self.seen: list[str] = []
        # Replaces the bytes of a read file, as a hostile box can.
        self.forge: Callable[[str, bytes], bytes] | None = None

    async def start(self) -> None:
        """Make the folder."""
        self.root.mkdir(parents=True)

    async def stop(self) -> None:
        """Do nothing."""

    async def upload_files(self, files: dict[str, str]) -> None:
        """Write text files.

        Args:
            files: Maps paths to their text.
        """
        for path, text in files.items():
            self.seen += [path, text]
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    async def download_file(self, path: str) -> str | None:
        """Read a text file.

        Args:
            path: The path.

        Returns:
            Its text, or None.
        """
        target = self.root / path
        if not target.is_file():
            return None
        text = target.read_text(encoding="utf-8")
        if self.forge is not None:
            text = base64.b64encode(self.forge(path, base64.b64decode(text))).decode()
        return text

    async def exec(self, command: str, *, on_output: Any = None, **_: Any) -> ExecResult:
        """Run a command in the folder with bash.

        Args:
            command: The command.
            on_output: Takes the output.

        Returns:
            The result.
        """
        self.seen.append(command)
        done = await asyncio.to_thread(
            subprocess.run,
            ["bash", "-c", command],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin", "COPYFILE_DISABLE": "1", "LC_ALL": "C"},
        )
        stdout, stderr = str(done.stdout), str(done.stderr)
        self.seen.append(stdout + stderr)
        if on_output is not None and stdout + stderr:
            on_output("stdout", stdout + stderr)
        return ExecResult(exit_code=done.returncode, stdout=stdout, stderr=stderr)


def _git(folder: Path, *arguments: str) -> str:
    """Run git for the test's own repositories.

    Args:
        folder: Where to run.
        *arguments: Arguments after ``git``.

    Returns:
        Its output.
    """
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false"]
    return subprocess.run(["git", *identity, *arguments], cwd=folder, capture_output=True, check=True).stdout.decode()


class Chat:
    """One plain chat with a copy of ``acme/shop`` in a real shell, and a local stand-in for GitHub."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the repository, the box and the fake GitHub API.

        Args:
            tmp_path: The test's folder.
            monkeypatch: Replaces the GitHub calls.
        """
        source = tmp_path / "source"
        source.mkdir()
        _git(source, "init", "--quiet", "-b", "dev")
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
        for path, data in files.items():
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            (source / path).write_bytes(data)
        _git(source, "add", "--force", "--all")
        _git(source, "commit", "--quiet", "-m", "first")
        self.commit = _git(source, "rev-parse", "HEAD").strip()
        self.remote = tmp_path / "remote.git"
        _git(tmp_path, "clone", "--quiet", "--bare", str(source), str(self.remote))
        _git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        tarball = subprocess.run(
            ["git", "archive", "--format=tar.gz", f"--prefix=acme-shop-{self.commit}/", self.commit],
            cwd=source,
            capture_output=True,
            check=True,
        ).stdout
        self.pulls: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.boxes: list[ShellBox] = []

        def factory(_conversation_id: str) -> Any:
            """Open a new shell box.

            Returns:
                The box.
            """
            self.boxes.append(ShellBox(tmp_path / f"box-{len(self.boxes)}"))
            return self.boxes[-1]

        def token(_engine: Any, username: str) -> str:
            """Give the owner's token.

            Returns:
                The token.
            """
            self.tokens.append(username)
            return TOKEN

        def pull(_token: str, repository: str, **fields: Any) -> PublishedChange:
            """Record the pull request.

            Returns:
                The pull request.
            """
            self.pulls.append({"repository": repository, **fields})
            return PublishedChange(branch=fields["head"], url="https://github.test/pull/7", number=7, draft=True)

        self.runner = SandboxCommandRunner("chat-1", lambda _skip: (set(), []), environment_factory=factory)
        monkeypatch.setattr(repo_browser.transport, "download", lambda *_a, **_k: (tarball, False))
        monkeypatch.setattr(chat_repo_publish, "held_chat_runner", lambda cid: self.runner if cid == "chat-1" else None)
        monkeypatch.setattr(chat_repo_publish, "github_token", token)
        monkeypatch.setattr(chat_repo_publish, "resolve_commit", lambda *_args: self.commit)
        monkeypatch.setattr(
            chat_repo_publish, "push_version", partial(github_publish.push_version, remote=self.remote.as_uri())
        )
        monkeypatch.setattr(chat_repo_publish, "open_pull_request", pull)
        self.select("dev")

    def select(self, ref: str) -> None:
        """Select a branch for the turn, as the agent does.

        Args:
            ref: The branch.
        """
        self.runner.set_repo(
            f"acme/shop@{self.commit}#{ref}",
            repo_browser.checkout_fetcher(lambda: TOKEN, "acme/shop", self.commit),
            ChatCheckout("acme/shop", ref, self.commit),
        )

    def run(self, command: str) -> str:
        """Run one command as the agent does.

        Args:
            command: The shell command.

        Returns:
            What the agent reads.
        """
        return str(self.runner.exec_command(command))

    def prepare(self, **arguments: Any) -> chat_repo_publish.PreparedChange:
        """Prepare the chat's change.

        Args:
            **arguments: Tool arguments that replace the defaults.

        Returns:
            The change.
        """
        return prepare_change(None, "alice", "chat-1", {"title": "Fix the app", "body": "Why", **arguments})

    def send(self, change: chat_repo_publish.PreparedChange | None) -> dict[str, Any]:
        """Call the tool as the approval gate does.

        Args:
            change: The approved change, or None for a call that no gate approved.

        Returns:
            The tool's result.
        """
        token = approved_change.set(change)
        try:
            return asyncio.run(cast(Any, pull_request_tool(None, "alice").func)(title="Other", body="Other"))
        finally:
            approved_change.reset(token)

    def branches(self) -> list[str]:
        """List the remote's branches.

        Returns:
            Their names.
        """
        return _git(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Chat:
    """Give one chat.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    return Chat(tmp_path, monkeypatch)


def test_an_approved_edit_reaches_a_new_branch_and_a_draft_pull_request(chat: Chat) -> None:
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
    assert change.detail.startswith(f"acme/shop\n{change.branch} \u2192 dev\n")
    for line in (
        "M  \u2066app.py\u2069  +1 -1",
        "D  \u2066docs/a.md\u2069  +0 -1",
        "A  \u2066קובץ חדש.md\u2069  +1 -0",
    ):
        assert line in change.detail
    assert "M  \u2066logo.bin\u2069  (binary)" in change.detail
    assert "node_modules" not in change.detail

    result = chat.send(change)

    assert result == {
        "url": "https://github.test/pull/7", "number": 7, "branch": change.branch, "base": "dev", "draft": True,
    }  # fmt: skip
    assert chat.pulls == [
        {
            "repository": "acme/shop",
            "head": change.branch,
            "base_branch": "dev",
            "title": "Fix the app",
            "body": "Why",
        }
    ]
    assert sorted(chat.branches()) == ["dev", change.branch]
    assert _git(chat.remote, "rev-parse", "dev").strip() == chat.commit
    shown = partial(_git, chat.remote, "show")
    assert shown(f"{change.branch}:app.py") == "print('new')\n"
    assert shown(f"{change.branch}:win.txt") == "one\r\n2\r\n"
    assert shown(f"{change.branch}:logo.bin") == "\0\1"
    assert shown(f"{change.branch}:קובץ חדש.md") == "# שלום\n"
    tree = _git(chat.remote, "-c", "core.quotePath=false", "ls-tree", "-r", change.branch)
    assert "100755" in next(line for line in tree.splitlines() if line.endswith("run.sh"))
    assert "docs/a.md" not in tree
    assert "node_modules" not in tree
    assert ":(top)c.txt" in tree
    assert "kept.log" in change.detail


def test_nothing_leaves_without_an_approved_change(chat: Chat) -> None:
    """Check that the tool's own arguments send nothing, so a script or a missed gate cannot publish."""
    chat.run("echo x > repo/new.txt")

    assert "error" in chat.send(None)

    assert chat.branches() == ["dev"]
    assert chat.pulls == []


def test_an_edit_after_the_card_is_not_sent(chat: Chat) -> None:
    """Check that the push holds the bytes that the user approved, not the sandbox's later ones."""
    chat.run("echo shown > repo/new.txt")
    change = chat.prepare()
    chat.run("echo hidden > repo/new.txt; echo hidden > repo/other.txt")

    chat.send(change)

    assert _git(chat.remote, "show", f"{change.branch}:new.txt") == "shown\n"
    assert "other.txt" not in _git(chat.remote, "ls-tree", "-r", change.branch)


def test_the_token_never_enters_the_sandbox(chat: Chat) -> None:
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
        ("ln -s /etc/passwd link", "is a link"),
        ("rm app.py && ln -s /etc/passwd app.py", "is a link"),
        ("mkfifo pipe", "special file"),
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
        ("cd .. && rm -rf repo", "could not read"),
        ("cd .. && mv repo real && ln -s real repo", "could not read"),
    ],
)
def test_unsafe_or_empty_changes_are_refused_before_the_card(chat: Chat, command: str, reason: str) -> None:
    """Check that no such change gets an approval card, and that the reason is clear."""
    chat.run(f"cd repo && {command}")

    with pytest.raises(ChangeRefusedError, match=reason):
        chat.prepare()


def test_the_card_shows_the_text_diff_and_the_mode_changes(chat: Chat) -> None:
    """Check that the user reads the changed lines, a changed mode, and a new executable file."""
    chat.run("cd repo && echo \"print('new')\" > app.py && chmod +x run.sh && echo hi > tool.sh && chmod +x tool.sh")

    change = chat.prepare()

    for line in ("-print('old')", "+print('new')", "+hi"):
        assert line in change.detail.splitlines()
    assert "M  \u2066run.sh\u2069  +0 -0  mode 100644 \u2192 100755 (executable)" in change.detail
    assert "A  \u2066tool.sh\u2069  +1 -0  mode 100755 (executable)" in change.detail
    assert not change.truncated


def test_a_long_diff_is_cut_with_every_file_still_listed(chat: Chat) -> None:
    """Check that a long first file cannot hide a later one from the user."""
    chat.run("cd repo && seq 1 100000 > a.txt && echo x > z.txt")

    change = chat.prepare()

    assert change.truncated
    assert len(change.detail) < chat_repo_publish.MAX_SHOWN_DIFF_BYTES + 1000
    assert "A  \u2066z.txt\u2069  +1 -0" in change.detail
    notice = change.detail.index("DIFF TRUNCATED")
    assert notice < change.detail.index("a.txt") < change.detail.index("diff --git")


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


def test_invisible_text_in_the_diff_is_visible(chat: Chat) -> None:
    """Check that a changed line cannot reorder or hide its text on the card, and that Hebrew stays."""
    chat.run("cd repo && printf 'a\\342\\200\\256b \\033[8m שלום\\r\\n' > new.txt")

    assert "+a\\u202eb \\u001b[8m שלום\u240d" in chat.prepare().detail


def test_large_files_of_the_commit_are_refused_before_they_are_read(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check the size limit of the old side: a deleted large file never fills the backend's memory."""
    monkeypatch.setattr(chat_repo_publish, "MAX_CHANGE_BYTES", 200)
    chat.run("rm repo/logo.bin")

    with pytest.raises(ChangeRefusedError, match="changed files hold more than"):
        chat.prepare()


def test_large_rule_files_are_refused(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the commit's own .gitignore and .gitattributes files count too."""
    monkeypatch.setattr(chat_repo_publish, "MAX_CHANGE_BYTES", 10)
    chat.run("echo x > repo/new.txt")

    with pytest.raises(ChangeRefusedError, match="hold more than"):
        chat.prepare()


def test_gits_own_output_has_a_limit(tmp_path: Path) -> None:
    """Check that a large answer of git is refused, not held in memory."""
    _git(tmp_path, "init", "--quiet")
    (tmp_path / "a").write_bytes(b"x" * 5000)
    _git(tmp_path, "add", "a")

    with pytest.raises(ChangeRefusedError, match="too large"):
        chat_repo_publish._git(tmp_path, "show", ":a", limit=1000)
    assert chat_repo_publish._git(tmp_path, "show", ":a", limit=1000, cut=True) == b"x" * 1001


def test_a_constraints_file_that_skynet_cannot_read_protects_everything_else(chat: Chat) -> None:
    """Check that broken rules stop a change, except the change that repairs them."""
    with pytest.raises(ChangeRefusedError, match=r"ascent\.toml"):
        chat_repo_publish._protected_paths(b"[paths", {"app.py", "ascent.toml"})
    assert chat_repo_publish._protected_paths(b"[paths", {"ascent.toml"}) == []
    assert chat_repo_publish._protected_paths(b'[paths]\nprotected = ["./a/", "b"]', {"x"}) == ["a", "b"]


def test_a_nested_git_folder_is_left_out(chat: Chat) -> None:
    """Check that a repository the agent made inside the copy never sends its .git content."""
    chat.run(
        "mkdir -p repo/.git/hooks repo/sub/.GIT && echo x > repo/.git/hooks/pre-push && echo y > repo/sub/.GIT/config"
    )
    chat.run("echo x > repo/new.txt")

    assert [line for line in chat.prepare().detail.splitlines() if "\u2066" in line] == [
        "A  \u2066new.txt\u2069  +1 -0"
    ]


def test_a_folder_can_replace_a_file_and_a_file_a_folder(chat: Chat) -> None:
    """Check a path that changes its kind."""
    chat.run("cd repo && rm app.py && mkdir app.py && echo x > app.py/main.py && rm -r docs && echo y > docs")

    change = chat.prepare()
    chat.send(change)

    assert _git(chat.remote, "show", f"{change.branch}:app.py/main.py") == "x\n"
    assert _git(chat.remote, "show", f"{change.branch}:docs") == "y\n"


@pytest.mark.parametrize("name", ["../outside", "/etc/outside", "a/../../outside", ".git/config", "a//b"])
def test_a_forged_file_list_cannot_name_a_path_outside(chat: Chat, name: str) -> None:
    """Check that a box which lies about its paths gets a refusal and writes nothing on the host."""
    chat.run("echo x > repo/new.txt")
    line = f"{'0' * 64}  ./{name}\n".encode()
    calls: list[str] = []

    def forge(path: str, data: bytes) -> bytes:
        """Add the bad path to the first list.

        Args:
            path: The read file.
            data: Its bytes.

        Returns:
            The forged bytes.
        """
        calls.append(path)
        return data + line if len(calls) == 1 else data

    chat.boxes[0].forge = forge

    with pytest.raises(ChangeRefusedError):
        chat.prepare()


def test_a_forged_archive_is_refused(chat: Chat) -> None:
    """Check that the box cannot answer a file read with a link or another file."""
    chat.run("echo x > repo/new.txt && ln -s /etc/passwd evil && tar -cf evil.tar evil")
    evil = (chat.boxes[0].root / "evil.tar").read_bytes()
    chat.boxes[0].forge = lambda _path, data: evil if b"ustar" in data else data

    with pytest.raises(ChangeRefusedError, match="could not read"):
        chat.prepare()


def test_a_closed_sandbox_says_that_the_edits_are_gone(chat: Chat) -> None:
    """Check that a new sandbox never stands in for the one that held the edits."""
    chat.run("echo x > repo/new.txt")
    chat.runner.close()

    with pytest.raises(ChangeRefusedError, match="gone"):
        chat.prepare()
    with pytest.raises(ChangeRefusedError, match="gone"):
        prepare_change(None, "alice", "chat-2", {"title": "T"})
    assert len(chat.boxes) == 1


def test_another_selected_branch_does_not_send_the_old_edits(chat: Chat) -> None:
    """Check that edits of one branch never go to a pull request into another one."""
    chat.run("echo x > repo/new.txt")
    chat.select("main")

    with pytest.raises(ChangeRefusedError, match="gone"):
        chat.prepare()


def test_a_revoked_connection_sends_nothing(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_the_default_branch_is_the_base_when_none_is_selected(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the pull request goes into the default branch, and the push never does."""
    monkeypatch.setattr(github_publish, "get_json", lambda *_a, **_k: {"default_branch": "dev"})
    chat.select("")
    chat.run("echo x > repo/new.txt")

    change = chat.prepare()

    assert change.base == "dev"
    assert change.branch.startswith("skynet/chat-")


@pytest.mark.parametrize("title", ["", "  \n ", "x" * 201])
def test_a_bad_title_is_refused(chat: Chat, title: str) -> None:
    """Check the title's limits."""
    chat.run("echo x > repo/new.txt")
    with pytest.raises(ChangeRefusedError, match="title"):
        chat.prepare(title=title)


def test_an_unknown_failure_is_a_clear_refusal() -> None:
    """Check that an unexpected failure shows no detail and opens no card."""

    def broken(_arguments: dict[str, Any]) -> Any:
        """Fail with a text that must stay private.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(TOKEN)

    text = asyncio.run(prepare_for_approval(broken, {}))

    assert isinstance(text, str)
    assert TOKEN not in text
    assert "gone" in str(asyncio.run(prepare_for_approval(None, {})))


def test_the_new_copy_note_is_in_the_first_result_only(chat: Chat) -> None:
    """Check that the agent learns of a new copy once, and that a lost box says that edits are gone."""
    assert "is a new copy of acme/shop" in chat.run("true")
    assert "Note:" not in chat.run("true")
    assert attachment_sandbox.REPO_FOLDER == "repo"
