"""Hold the copies of several repositories in one chat sandbox (SKY-1409).

The chat's selected repository keeps its place at ``repo/``. Each repository
that the user added has a folder of its own under ``added-repos/``, with the
same layout and a ``chat_workspaces`` row of its own. The rows make the limits,
the changes view and the pull request work for each repository alone. Only the
selected repository's row records commands and the sandbox's image.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from ...sandbox.environment import ExecResult, SandboxEnvironment
from .chat_workspace import (
    EXTRA_FOLDER,
    DurableCopy,
    RepoChoice,
    SavedWorkspace,
    SaveError,
    stopped_note,
)

MAX_EXTRA_REPOSITORIES = 4


def extra_folder(repository: str) -> str:
    """Name the folder of an added repository, which holds its ``repo/``.

    Args:
        repository: ``owner/name``.

    Returns:
        The path from the workspace folder.
    """
    return f"{EXTRA_FOLDER}/{repository.replace('/', '__')}"


def _keys(choices: Iterable[RepoChoice]) -> frozenset[tuple[str, str, bool]]:
    """Name what a sandbox must open again for.

    Args:
        choices: The added repositories.

    Returns:
        Each repository and branch, and whether the user has no access.
    """
    return frozenset((choice.repository, choice.ref, choice.state == "refused") for choice in choices)


class FolderBox:
    """Show one folder of a sandbox as a sandbox of its own, for the code that fills and saves a copy."""

    def __init__(self, env: SandboxEnvironment, folder: str) -> None:
        """Point at the folder.

        Args:
            env: The sandbox.
            folder: The path from the workspace folder.
        """
        self._env = env
        self._folder = folder

    async def exec(self, command: str, *, timeout_sec: float) -> ExecResult:
        """Run a command in the folder.

        Args:
            command: The shell command.
            timeout_sec: The command's limit.

        Returns:
            The result.
        """
        folder = shlex.quote(self._folder)
        # Without the folder no command may run, because it would touch the workspace around it.
        return await self._env.exec(f"mkdir -p {folder} && cd {folder} || exit 1\n{command}", timeout_sec=timeout_sec)

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files in the folder.

        Args:
            files: Maps paths in the folder to their text.
        """
        await self._env.upload_files({f"{self._folder}/{path}": text for path, text in files.items()})

    async def download_file(self, path: str) -> str | None:
        """Read a text file in the folder.

        Args:
            path: The path in the folder.

        Returns:
            Its text, or None when there is none.
        """
        return await self._env.download_file(f"{self._folder}/{path}")


class CopyGroup:
    """Save, close and restore the copies of one sandbox together, with the interface of one copy."""

    def __init__(self, main: DurableCopy, asked: Iterable[RepoChoice] = ()) -> None:
        """Start with the selected repository's copy.

        Args:
            main: The copy at ``repo/``.
            asked: The added repositories of the turn, also the ones that cannot open.
        """
        self.main = main
        self.extras: list[DurableCopy] = []
        self._asked = _keys(asked)
        self._note = ""

    def add(self, extra: DurableCopy) -> None:
        """Take the copy of an added repository.

        Args:
            extra: The copy.
        """
        self.extras.append(extra)
        if extra.saved.stopped:
            # It was the selected repository when these commands ran, and it records none of its own here.
            self.tell(extra.saved.repository, stopped_note(extra.saved.stopped))

    def tell(self, repository: str, note: str) -> None:
        """Keep a note about an added repository for the next command's result.

        Args:
            repository: ``owner/name``.
            note: The note, whose paths start at the repository's folder.
        """
        if note:
            self._note += f"About {repository}, whose folder is {extra_folder(repository)}/: {note.strip()}\n\n"

    @property
    def saved(self) -> SavedWorkspace:
        """Return the selected repository's saved state."""
        return self.main.saved

    @property
    def background(self) -> bool:
        """Tell whether a finished command left a process."""
        return self.main.background

    @property
    def skipped(self) -> tuple[str, ...]:
        """List the paths that the last save could not read, from the workspace folder."""
        return (
            *self.main.skipped,
            *(f"{extra_folder(extra.saved.repository)}/{path}" for extra in self.extras for path in extra.skipped),
        )

    @property
    def failure(self) -> str:
        """Return why the last save failed, or an empty string."""
        failed = [self.main.failure] if self.main.failure else []
        return " ".join([*failed, *(f"{extra.saved.name}: {extra.failure}" for extra in self.extras if extra.failure)])

    def check(self) -> None:
        """Ask the sandbox for a sign of life."""
        self.main.check()

    def matches(self, choice: RepoChoice, asked: Iterable[RepoChoice]) -> bool:
        """Tell whether the sandbox was opened for this selection.

        Args:
            choice: The selected repository.
            asked: The added ones.

        Returns:
            True when it was.
        """
        return self.main.matches(choice) and self._asked == _keys(asked)

    def attach(self, env: SandboxEnvironment) -> None:
        """Set the running sandbox to read and write.

        Args:
            env: The sandbox.
        """
        self.main.attach(env)
        for extra in self.extras:
            extra.attach(cast(SandboxEnvironment, FolderBox(env, extra_folder(extra.saved.repository))))

    def image(self) -> Mapping[str, Any] | None:
        """Return the image that holds exactly the saved files of every copy.

        Returns:
            The image, or None.
        """
        image = self.main.saved.image
        if image is None:
            return None
        held = {key: item.get("state") for key, item in (image.get("extras") or {}).items()}
        return image if held == {extra.saved.id: extra.saved.state() for extra in self.extras} else None

    def resume(self) -> None:
        """Take over the files of a sandbox that started from :meth:`image`.

        Raises:
            WorkspaceError: When the files are not the ones that the image was made of.
        """
        extras = (self.main.saved.snapshot or {}).get("extras") or {}
        self.main.resume()
        for extra in self.extras:
            extra.resume(extras[extra.saved.id]["shape"])

    def begin(self, command: str) -> str:
        """Record a command before it starts.

        Args:
            command: The agent's command.

        Returns:
            The command's id.
        """
        return self.main.begin(command)

    def forget(self, command_id: str) -> None:
        """Drop a command whose sandbox is lost.

        Args:
            command_id: What :meth:`begin` returned.
        """
        self.main.forget(command_id)

    def take_note(self) -> str:
        """Take the text to put before the next command's result.

        Returns:
            The text, or an empty string.
        """
        for extra in self.extras:
            self.tell(extra.saved.repository, extra.take_note())
        note, self._note = self._note, ""
        return self.main.take_note() + note

    def take_skipped(self) -> str:
        """Take the text about files that no save can read, when they are other ones than the last time.

        Returns:
            The text, or an empty string.
        """
        added = (
            f"In {extra_folder(extra.saved.repository)}/: {text}"
            for extra in self.extras
            if (text := extra.take_skipped())
        )
        return " ".join(text for text in (self.main.take_skipped(), *added) if text)

    def save(self, done: str | None = None) -> None:
        """Save every copy. One that cannot be saved does not stop the others.

        Args:
            done: The command that just ended.

        Raises:
            BoxLostError: When the sandbox does not answer.
            SaveError: When the files of a copy cannot be saved.
            SupersededError: When a newer sandbox took over.
        """
        failed = ""
        # The selected repository's row forgets the command, so it is the last one.
        for extra in self.extras:
            try:
                extra.save()
            except SaveError as error:
                failed += f"In {extra.saved.name}: {error} "
        self.main.save(done=done, complete=not failed)
        if self.main.saved.image is not None and self.image() is None:
            self.main.forget_snapshot()
        if failed:
            raise SaveError(failed.strip())

    def close(self, copied: Iterable[str], stopped: Callable[[], None] = lambda: None) -> None:
        """Keep an image of the saved sandbox and stop it.

        Args:
            copied: The chat's attached files that the sandbox holds.
            stopped: Hears that the provider stopped the sandbox, directly after it did.

        Raises:
            WorkspaceError: When the sandbox does not hold exactly the saved files.
        """
        self.main.close(
            copied,
            {extra.saved.id: {"state": extra.saved.state(), "shape": extra.shape()} for extra in self.extras},
            stopped,
        )

    def forget_snapshot(self) -> None:
        """Delete an image that no return can use."""
        self.main.forget_snapshot()

    def restore(self) -> None:
        """Put the saved difference of every copy over the commits' files, which the caller unpacked.

        Raises:
            WorkspaceError: When the sandbox does not hold exactly the saved files afterwards.
        """
        self.main.restore()
        for extra in self.extras:
            extra.restore()


__all__ = ["MAX_EXTRA_REPOSITORIES", "CopyGroup", "FolderBox", "extra_folder"]
