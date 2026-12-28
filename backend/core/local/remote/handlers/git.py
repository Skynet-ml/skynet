"""Let a paired phone use Git and pull requests in an approved folder (SKY-1715).

:mod:`core.local.git_actions` does the work and knows the rules of Git. This file finds the repository in the approved
folder, tells whether an agent works in it, and asks the limits again before each step that changes something.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Callable, Collection, Generator, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from ....api.routers.chat_turns import chat_turns
from ....remote_control.protocol import GIT_STATUS, Code, Result
from ....safe_paths import check_links
from ....service_gateway.agents.cli_turn import running_cli_calls
from ....storage.models import AgentConversationModel
from ... import git_actions
from ...chat_providers import kept_clis
from ...git_actions import Expected, GitActionError, to_answer
from .. import git_approvals
from ..policy import LimitError, Limits, _holds, chat_folders, path_in
from ..topics import _is
from .base import CommandContext, FixedText, GroupHandler, Run

logger = logging.getLogger(__name__)

Work = Callable[[Path, dict[str, Any]], Any]
# The switch of the person waits for it.
_APPROVE_SECONDS = 3.0


class Handler(GroupHandler):
    """The handler of the group ``git``."""

    group = "git"
    # Whether Git was on, and the approved folders, at the last change of the limits.
    _known: tuple[bool, frozenset[str]] | None = None

    def limits_changed(self, limits: Limits) -> None:
        """Keep which hooks the repositories have when the person allows Git, or a folder while Git is on.

        The first call after a start of the app is no answer of the person, so it keeps nothing.

        Args:
            limits: The limits now.
        """
        before = self._known
        self._known = now = ("git" in limits.groups, frozenset(folder.path for folder in limits.folders))
        if before is None or not now[0]:
            return
        folders = now[1] - before[1] if before[0] else now[1]
        if before[0] and not folders:
            return
        engine, username = self.services.engine, self.services.user.username
        if not before[0]:
            git_approvals.forget(engine, username)
        end, left = time.monotonic() + _APPROVE_SECONDS, 0
        for place in self._repositories(folders):
            if time.monotonic() > end:
                left += 1
                continue
            try:
                programs = git_actions.read_programs(place)
            except GitActionError:
                left += 1
                continue
            if programs.own is not None:
                git_approvals.approve(engine, username, str(place), programs.own)
            # A yes to one folder is no yes to a setting that all repositories share.
            if programs.user is not None and not before[0]:
                git_approvals.approve(engine, username, "", programs.user)
        if left:
            logger.warning("The Git programs of %d folders were not read, so a phone cannot change them", left)

    def _repositories(self, folders: Collection[str]) -> list[Path]:
        """List the approved folders, and the repositories of the chats in them.

        Args:
            folders: The approved folders.

        Returns:
            The real paths, each one time.
        """
        found = {Path(folder): None for folder in sorted(folders)}
        with Session(self.services.engine) as session:
            rows = session.scalars(self._chats())
            inside = [folder for row in rows for folder in chat_folders(row)]
        for folder in inside:
            for approved in folders:
                if _holds(approved, folder):
                    with contextlib.suppress(LimitError, OSError):
                        found[_top(approved, folder)] = None
        return list(found)

    def commands(self) -> Mapping[str, Run]:
        """Return the commands for Git.

        Returns:
            The function of each command. All run in a worker thread.
        """
        works: dict[str, Work] = {
            "git.status": lambda folder, body: self._status(folder, body["folder_id"]),
            "git.diff": lambda folder, body: git_actions.read_diff(folder, body["path"], body["hash"]),
            "git.branches": lambda folder, _body: git_actions.list_branches(folder),
            "git.make_branch": lambda folder, body: git_actions.make_branch(
                folder, _expected(body), body["name"], lambda: self._agent_works(folder)
            ),
            "git.switch": lambda folder, body: git_actions.switch_branch(
                folder, _expected(body), body["name"], lambda: self._agent_works(folder)
            ),
            "git.commit": lambda folder, body: git_actions.commit_files(
                folder,
                _expected(body),
                {file["path"]: file["hash"] for file in body["files"]},
                body["message"],
                lambda: self._agent_works(folder),
            ),
            "git.pull": lambda folder, body: git_actions.pull(
                folder, _expected(body), lambda: self._agent_works(folder)
            ),
            "git.push": lambda folder, body: git_actions.push(folder, _expected(body)),
            "git.open_pull_request": lambda folder, body: git_actions.open_pull_request(
                folder,
                _expected(body),
                title=body["title"],
                body=body["body"],
                base=body.get("base"),
                draft=body["draft"],
            ),
            "git.read_pull_request": lambda folder, _body: _found(git_actions.read_pull_request(folder)),
        }
        return {name: self._command(work) for name, work in works.items()}

    def _command(self, work: Work) -> Run:
        """Wrap the work of one command with the folder, the limits, the log and the refusals.

        Args:
            work: Gets the top folder of the repository and the body. It returns a result of ``git_actions``.

        Returns:
            The function for the bridge.
        """

        def run(context: CommandContext) -> Result:
            """Do the work.

            Args:
                context: The command.

            Returns:
                The answer.
            """
            body = context.body
            if (approved := context.folder) is None:
                raise LimitError("folder")
            folder = self._repository(context)
            _check_place(folder, approved)
            context.detail.update(
                {"folder": str(folder), **{key: body[key] for key in ("branch", "commit") if key in body}}
            )
            programs = git_approvals.read(self.services.engine, self.services.user.username, str(folder))
            try:
                with git_actions.guarded(lambda: _still_allowed(context, folder, approved), programs):
                    answer = to_answer(work(folder, body))
            except GitActionError as error:
                _check_place(folder, approved)
                refused: dict[str, Any] = {}
                if error.reason == "changed":
                    refused = self._new_status(folder, body["folder_id"], approved)
                # Only a text without the path of a file may go into the log.
                message = str(error) if error.detail else FixedText(error)
                return Result(Code.FAILED, refused, reason=error.reason, message=message)
            _check_place(folder, approved)
            if "changed" in answer:
                context.detail.update(branch=answer["branch"], commit=answer["commit"])
                # The message list has no field for it.
                if answer.pop("upstream", False):
                    context.detail["upstream"] = "set"
            elif "folder_name" in answer:
                answer = _with_place(answer, folder, approved)
            elif "draft" in answer:
                context.detail["pull_request"] = answer["url"]
            return Result(Code.OK, answer)

        return run

    def _repository(self, context: CommandContext) -> Path:
        """Find the repository that a command means.

        With a chat, it is the repository that holds the folder of the chat, for example one clone in the folder of
        all clones. It is never above the approved folder. Without a chat, it is the approved folder itself.

        Args:
            context: The command. Its chat and its folder are approved.

        Returns:
            The real path of the top folder, which is the approved folder or inside it. It can be a folder without Git.

        Raises:
            LimitError: The chat works in another folder than the command names, or the real path of
                the folder of the chat is not below the approved folder any more.
        """
        approved = context.folder
        if approved is None:
            raise LimitError("folder")
        if not context.command.chat_id:
            return Path(approved)
        with Session(self.services.engine) as session:
            row = session.get(AgentConversationModel, context.command.chat_id)
            folders = chat_folders(row) if row is not None else []
        inside = next((folder for folder in folders if _holds(approved, folder)), None)
        if inside is None:
            raise LimitError("chat")
        return _top(approved, inside)

    def _chats(self) -> Select[tuple[AgentConversationModel]]:
        """Select the chats of the user that can work in a repository.

        Returns:
            The query.
        """
        return select(AgentConversationModel).where(
            AgentConversationModel.username == self.services.user.username,
            AgentConversationModel.repo_provider.in_(("local", "github")),
        )

    def _status(self, folder: Path, folder_id: str) -> dict[str, Any]:
        """Read the status with the fields that only this handler knows.

        Args:
            folder: The top folder of the repository.
            folder_id: The id that the phone sent.

        Returns:
            A value of ``GIT_STATUS``.
        """
        return {
            **to_answer(git_actions.read_status(folder)),
            "folder_id": folder_id,
            "folder_name": folder.name.encode("utf-8", "replace").decode()[:256],
            "agent_works": self._agent_works(folder),
        }

    def _new_status(self, folder: Path, folder_id: str, approved: str) -> dict[str, Any]:
        """Read the status for the answer to a command that was too late.

        Args:
            folder: The top folder of the repository.
            folder_id: The id that the phone sent.
            approved: The real path of the approved folder.

        Returns:
            The body of the refusal. It is empty when Git cannot read the folder now.
        """
        try:
            return {"status": _with_place(self._status(folder, folder_id), folder, approved)}
        except GitActionError:
            return {}

    def _agent_works(self, folder: Path) -> bool:
        """Tell whether an agent of any local chat can change files in a repository now.

        Args:
            folder: The top folder of the repository.

        Returns:
            True for a turn of the desk or of a phone, and for work that a CLI goes on with after its turn. The
            chat can work in the repository, below it, or in a folder that holds it.
        """
        live = {turn.chat_id for turn in self.services.turns.all_running()}
        with Session(self.services.engine) as session:
            for row in session.scalars(self._chats()):
                # First what costs nothing: most chats do nothing now.
                works = row.id in live or chat_turns.may_run(row)
                if not works and not (kept_clis.kept and running_cli_calls(row.id)):
                    continue
                if any(_overlap(str(folder), found) for found in chat_folders(row)):
                    return True
        return False


def _top(approved: str, inside: str) -> Path:
    """Find the top folder of the repository that holds a folder, not above the approved folder.

    Args:
        approved: The real path of the approved folder.
        inside: A folder in it.

    Returns:
        The real path. It is the folder itself when it is in no repository.

    Raises:
        LimitError: The real path of the folder is not below the approved folder any more.
    """
    real = Path(os.path.realpath(inside))
    top: Path | None = None
    # By the identity on the disk: on a Mac, two paths with other letter case can be one folder.
    root = os.lstat(approved)
    for step in (real, *real.parents):
        if top is None and os.path.lexists(step / ".git"):
            top = step
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(os.lstat(step), root):
                return top or real
    # The folder of the chat moved, or a link on its path changed, after the check. So nobody knows what is above it.
    raise LimitError("folder")


def _with_place(status: dict[str, Any], folder: Path, approved: str) -> dict[str, Any]:
    """Add the way from the approved folder to the repository.

    The paths of a status start in the repository, but a file command reads from the approved folder.

    Args:
        status: A value of ``GIT_STATUS``.
        folder: The top folder of the repository.
        approved: The real path of the approved folder.

    Returns:
        The status. It has no ``folder_path`` when the contract has no form for the way.
    """
    path = path_in(approved, str(folder))
    if path is None or not _is(path, GIT_STATUS["properties"]["folder_path"]):
        return status
    return {**status, "folder_path": path}


def _expected(body: Mapping[str, Any]) -> Expected:
    """Read what the person saw.

    Args:
        body: The body of a command that writes.

    Returns:
        The branch, the commit and the remote.
    """
    return Expected(body["branch"], body["commit"], body["remote_key"])


def _found(pull: git_actions.PullRequestState | None) -> dict[str, Any]:
    """Write the answer for the pull request of a branch.

    Args:
        pull: The pull request, or ``None``.

    Returns:
        The body.
    """
    return {"pull_request": to_answer(pull)} if pull is not None else {}


def _overlap(repository: str, chat_folder: str) -> bool:
    """Tell whether a chat works in a repository, below it, or in a folder that holds it.

    Args:
        repository: The real path of the repository.
        chat_folder: The folder of the chat. It can have links.

    Returns:
        False also when the disk gives an error.
    """
    if _holds(repository, chat_folder):
        return True
    try:
        # Before anything follows a link: Windows would send the user's login to the server that it leads to.
        check_links(chat_folder)
        return _holds(os.path.realpath(chat_folder), repository)
    except OSError:
        return False


def _check_place(folder: Path, approved: str) -> None:
    """Refuse a repository that is not in the approved folder now, for example because a link replaced it.

    Args:
        folder: The real path of the repository.
        approved: The approved folder.

    Raises:
        LimitError: The path leads to another place now.
    """
    if os.path.realpath(folder) != str(folder) or not _holds(approved, str(folder)):
        raise LimitError("folder")


@contextlib.contextmanager
def _still_allowed(context: CommandContext, folder: Path, approved: str) -> Generator[None]:
    """Hold back a change of the limits while one step of a write starts.

    Args:
        context: The command.
        folder: The top folder of the repository.
        approved: The approved folder.

    Yields:
        Nothing.

    Raises:
        LimitError: The limits do not allow the command any more.
    """
    with context.commit():
        _check_place(folder, approved)
        yield
