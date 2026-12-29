"""Start a new chat for a paired phone from the choices of the capability report (SKY-1719).

:func:`start_chat` is the whole start. The ids of the chat and its first turn come from the ``client_turn_id`` of the
phone, so a repeat finds the stored chat also after a restart of the backend, and starts nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from weakref import WeakValueDictionary

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ....api.errors import DomainError
from ....config import settings
from ....connectors.github import PROVIDER
from ....connectors.github_repo import RepoFetchError
from ....remote_control.protocol import Code, Command, Result
from ....storage.models import AgentConversationModel
from ... import byok_sync, cli_accounts, command_sandbox, git_access, workspace
from ...clones import WorkspaceError, existing_clone
from .. import capabilities, policy
from ..capabilities import Choice, ChoiceError, Choices
from ..policy import LimitError, Limits
from ..turns import RemoteTurn
from .base import CommandContext, FixedText, GroupHandler, Run, Services

logger = logging.getLogger(__name__)

_IDS = uuid.UUID("5d3f0f0e-6c3c-4d0a-9a53-0b7a9c1f1719")
_SYNC_SECONDS = 20.0
# The time zone field of a chat message holds no more.
_TIME_ZONE_CHARS = 64
# What the chat itself can refuse, as the phone knows it.
_START_REFUSALS = {
    "billing.insufficient_funds": ("no_credit", "Your Skynet credit is used up."),
    "local.folder_not_picked": ("folder_not_allowed", capabilities.REFUSALS["folder_not_allowed"]),
    "models.unknown_model": ("model_not_found", capabilities.REFUSALS["model_not_found"]),
    "billing.byok_missing_connection": ("key_not_working", capabilities.REFUSALS["key_not_working"]),
    "billing.byok_key_undecryptable": ("key_not_working", capabilities.REFUSALS["key_not_working"]),
}
_NOT_STARTED = ("start_failed", "The chat did not start.")
# How often the phone hears of a step that goes on, so that a phone that comes back sees it too.
_TELL_SECONDS = 10.0
# Two copies of one start at the same time wait for each other.
_starts: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


@dataclass(frozen=True)
class NewChat:
    """A checked start. The chat and its first turn must get these ids."""

    chat_id: str
    turn_id: str
    text: str = field(repr=False)
    choice: Choice
    media_ids: tuple[str, ...]
    language: str
    time_zone: str

    def request_fields(self) -> dict[str, Any]:
        """Return the fields of the ``GeneralistAgentRequest`` that starts the chat, as the desktop window sends it.

        Returns:
            The fields. There is no ``conversation_id``, because the message makes the chat.
        """
        choice, sandbox = self.choice, command_sandbox.remembered()
        place = (
            {"repo_provider": "github", "repository": choice.repository, "repo_branch": choice.branch}
            if choice.repository
            else {"repo_provider": "local", "repo_path": choice.folder}
        )
        return {
            "user_message": self.text,
            "model": choice.model.value,
            "reasoning_effort": choice.effort,
            "fast_mode": choice.fast,
            "interaction_mode": "plan" if choice.plan else "default",
            "trust_mode": choice.mode.value,
            "cli_account": choice.account.id if choice.account else None,
            "workspace": place,
            "media_ids": list(self.media_ids),
            "locale": self.language,
            "timezone": self.time_zone if len(self.time_zone) <= _TIME_ZONE_CHARS else None,
            # The request has "off" as its default, which would undo the choice of the person at the desk.
            **({} if sandbox is None else {"command_sandbox": sandbox}),
        }


def is_stored(engine: Engine, username: str, chat_id: str) -> bool:
    """Tell whether an earlier copy of a start made its chat.

    Args:
        engine: The local database.
        username: The local user.
        chat_id: The id from :func:`ids_for`.

    Returns:
        Whether the user has the chat.
    """
    with Session(engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        return row is not None and row.username == username


def sync_keys(engine: Engine, username: str) -> None:
    """Get the saved keys of the linked account, also when another sync runs now.

    Args:
        engine: The local database.
        username: The local user.
    """
    byok_sync.sync_keys(engine, username)
    # During another sync the call returns at once, and that sync then runs one more time.
    end = time.monotonic() + _SYNC_SECONDS
    while byok_sync._running and time.monotonic() < end:
        time.sleep(0.05)


def ask_sign_in(provider_id: str, account: cli_accounts.CliAccount | None) -> bool | None:
    """Ask Claude Code or Codex whether an account is signed in, because the person can sign in after the last list.

    The status command opens no sign-in. The other CLIs have no such command, so for them the last answer counts.

    Args:
        provider_id: The CLI.
        account: The account.

    Returns:
        The answer, or ``None`` when nobody knows.
    """
    if account is not None:
        try:
            answer = cli_accounts.signed_in(provider_id, account.id)
        except cli_accounts.AccountError:
            answer = None
        if answer is not None:
            return answer
    return capabilities.known_sign_in(provider_id, account)


def has_branch(choice: Choice) -> bool:
    """Ask GitHub whether the branch of a new clone is still there, before anything is downloaded.

    Args:
        choice: The choice, with a repository.

    Returns:
        Whether the repository has exactly this branch.

    Raises:
        RepoFetchError: Git cannot read the repository.
    """
    method = git_access.method_for(PROVIDER)
    if method is None or choice.repository is None:
        raise RepoFetchError("Only the desktop app clones a repository into a local folder.")
    ref = f"refs/heads/{choice.branch}"
    # The list can also have a longer name that ends the same.
    return any(name == ref for _, name in git_access._ls_remote(method, choice.repository, ref))


def clone(choice: Choice) -> None:
    """Clone the repository of a new chat when it has no clone yet.

    Args:
        choice: The choice, with a repository.
    """
    assert choice.repository is not None
    workspace.ensure_clone(settings.local_state_dir, choice.repository, choice.branch)


@dataclass(frozen=True)
class Steps:
    """What :func:`start_chat` needs. Only ``start`` runs on the event loop."""

    # Reads the choices and the limits again, each time.
    read: Callable[[], Choices]
    is_stored: Callable[[str], bool]
    sync_keys: Callable[[], None]
    # Runs the message of :meth:`NewChat.request_fields` as the chat route does, and returns after it is stored.
    start: Callable[[NewChat], Awaitable[None]]
    # Asks the limits again, and raises ``LimitError``.
    check_limits: Callable[[], None]
    has_branch: Callable[[Choice], bool]
    # Tells the phone the step that runs now: ``clone`` or ``start``.
    tell: Callable[[str], None]
    signed_in: Callable[[str, cli_accounts.CliAccount | None], bool | None] = ask_sign_in
    clone: Callable[[Choice], None] = clone


def refused(reason: str, message: str | None = None) -> Result:
    """Write the answer for a choice that the computer refuses.

    Args:
        reason: A code of :data:`~..capabilities.REFUSALS`, or ``no_credit`` or ``start_failed``.
        message: Another text than the one of the code, with no value in it.

    Returns:
        ``not_allowed`` for a mode above a limit, else ``failed``.
    """
    code = Code.NOT_ALLOWED if reason in ("mode_above_limit", "full_access_off") else Code.FAILED
    return Result(code, reason=reason, message=FixedText(message or capabilities.REFUSALS[reason]))


def limit_refused(error: LimitError, body: Mapping[str, Any]) -> Result:
    """Write the answer for a start that :func:`~..policy.check` refused, so that the phone can say what to change.

    Args:
        error: The refusal.
        body: The body of the command.

    Returns:
        The answer. Another limit than the one of the folder or the mode has no reason.
    """
    if error.reason == "folder":
        return refused("repository_not_allowed" if "repository" in body else "folder_not_allowed")
    if error.reason == "mode":
        return refused("full_access_off" if body["permission_mode"] == "full_access" else "mode_above_limit")
    return Result(Code.NOT_ALLOWED)


def ids_for(username: str, phone_id: str, client_turn_id: str) -> tuple[str, str]:
    """Make the ids of a chat and its first turn from the id that the phone gave the start.

    Args:
        username: The local user.
        phone_id: The phone. Another phone cannot name the chat with the same id.
        client_turn_id: The id from the phone.

    Returns:
        The id of the chat and the id of the turn.
    """
    name = f"{username}\n{phone_id}\n{client_turn_id}"
    return str(uuid.uuid5(_IDS, f"chat\n{name}")), str(uuid.uuid5(_IDS, f"turn\n{name}"))


async def start_chat(username: str, phone_id: str, body: Mapping[str, Any], steps: Steps) -> Result:
    """Run a ``new_chat.start`` that the limits allow.

    Args:
        username: The local user.
        phone_id: The phone.
        body: The body of the command.
        steps: What the start calls.

    Returns:
        The ids of the chat and its turn, or why there is no chat.

    Raises:
        Exception: The start failed, and the chat stayed or nobody can tell.
    """
    chat_id, turn_id = ids_for(username, phone_id, body["client_turn_id"])
    started = Result(Code.OK, {"chat_id": chat_id, "turn_id": turn_id})
    lock = _starts.setdefault(chat_id, asyncio.Lock())
    async with lock:
        if await asyncio.to_thread(steps.is_stored, chat_id):
            return started
        try:
            choice = await asyncio.to_thread(_choose, body, steps)
            if choice.repository is not None and not await asyncio.to_thread(_has_clone, choice.repository):
                await _clone(choice, steps)
            # Another start can make the clone at the same time, on its own branch.
            if not await asyncio.to_thread(capabilities.is_on_branch, choice):
                raise ChoiceError("branch_not_found")
            steps.tell("start")
            await steps.start(
                NewChat(
                    chat_id=chat_id,
                    turn_id=turn_id,
                    text=body["text"],
                    choice=choice,
                    media_ids=tuple(body.get("media_ids", ())),
                    language=body["language"],
                    time_zone=body["time_zone"],
                )
            )
        except ChoiceError as error:
            return refused(error.reason)
        except LimitError as error:
            return limit_refused(error, body)
        except (WorkspaceError, RepoFetchError) as error:
            # The text of the error can name a folder.
            logger.warning("The clone for a new chat of a phone failed (%s)", type(error).__name__)
            return refused("repository_not_allowed", "Your computer cannot clone this repository.")
        except DomainError as error:
            logger.warning("A new chat of a phone did not start (%s)", error.code)
            reason, message = _START_REFUSALS.get(error.code, _NOT_STARTED)
            return refused(reason, message)
        except Exception as error:
            logger.warning("A new chat of a phone failed (%s)", type(error).__name__)
            # The chat can stay after an error. ``start_failed`` would let the phone start a second one, so the bridge
            # answers ``error``, which is not a sure end. A read that fails here gives the same answer.
            if await asyncio.to_thread(steps.is_stored, chat_id):
                raise
            return refused(*_NOT_STARTED)
    return started


def _has_clone(repository: str) -> bool:
    """Tell whether the clone of a repository is there.

    Args:
        repository: ``owner/name``.

    Returns:
        False also for a folder that a link took over; the clone step then refuses it.
    """
    return existing_clone(settings.local_state_dir, repository) is not None


async def _clone(choice: Choice, steps: Steps) -> None:
    """Clone the repository, and tell the phone about it until the clone ends.

    The limits are asked directly before each contact with GitHub. The clone can take minutes, so it does not hold back
    a change of a limit. The start asks the limits again before it stores the message. A clone that fails leaves
    nothing at its place, so the next try starts new.

    Args:
        choice: The choice, with a repository.
        steps: What the start calls.

    Raises:
        ChoiceError: GitHub does not have the branch any more.
        LimitError: A limit changed after the choices were checked.
    """

    def find_branch() -> bool:
        """Look for the branch, in one call with the check of the limits."""
        steps.check_limits()
        return steps.has_branch(choice)

    def clone_now() -> None:
        """Clone, in one call with the check of the limits."""
        steps.check_limits()
        steps.clone(choice)

    if not await asyncio.to_thread(find_branch):
        raise ChoiceError("branch_not_found")
    work = asyncio.create_task(asyncio.to_thread(clone_now))
    try:
        while not work.done():
            steps.tell("clone")
            await asyncio.wait({work}, timeout=_TELL_SECONDS)
    except asyncio.CancelledError:
        # The thread goes on to its end, and nobody waits for its error any more.
        work.add_done_callback(lambda task: task.cancelled() or task.exception())
        raise
    work.result()


def _choose(body: Mapping[str, Any], steps: Steps) -> Choice:
    """Check the choices, after a sync of the keys when a saved key can pay.

    Args:
        body: The body of the command.
        steps: What the start calls.

    Returns:
        The real values.

    Raises:
        ChoiceError: A choice is refused.
    """
    choices = steps.read()
    model = choices.models.get(body["model"])
    # A model that is not there can be one of a key that is new on the phone.
    if model is None or model.paid_by == "own_key":
        steps.sync_keys()
        choices = steps.read()
    return capabilities.resolve(choices, body, signed_in=steps.signed_in)


class Handler(GroupHandler):
    """The handler of the group ``new_chat``."""

    group = "new_chat"
    # A clone can take minutes, and nothing else of the group needs its result. Two copies of one start have a lock.
    urgent = frozenset({"new_chat.capabilities", "new_chat.start"})

    def __init__(self, services: Services) -> None:
        """Start with no known model.

        Args:
            services: The services.
        """
        super().__init__(services)
        # The id and the label of each real model value that a report or a start read.
        self._shown: dict[str, tuple[str, str]] = {}

    def commands(self) -> Mapping[str, Run]:
        """Return the report and the start."""
        return {"new_chat.capabilities": self._report, "new_chat.start": self._start}

    def policy_folder(self, command: Command, limits: Limits) -> str | None:
        """Name the clone of the repository of a new chat.

        Args:
            command: The command.
            limits: The limits of the user.

        Returns:
            The path, or ``None`` for a folder and for an id that is not known.
        """
        wanted = command.body.get("repository")
        if wanted is None:
            return None
        computer = self.services.computer
        return capabilities.repository_folder(
            self.services.engine, limits, wanted["repository_id"], computer_id=computer.id(), secret=computer.id_key()
        )

    def limit_refused(self, error: LimitError, command: Command) -> Result:
        """Say which choice of a start is outside the limits.

        Args:
            error: The refusal.
            command: The command.

        Returns:
            The answer.
        """
        if command.type != "new_chat.start":
            return super().limit_refused(error, command)
        return limit_refused(error, command.body)

    def read_choices(self, limits: Limits) -> Choices:
        """Collect what this computer can run.

        Args:
            limits: The limits now.

        Returns:
            The choices.
        """
        computer = self.services.computer
        choices = capabilities.read_choices(
            self.services.engine, limits, computer.model_menu(), computer_id=computer.id(), secret=computer.id_key()
        )
        # A new map, because another thread can read the old one now. A model that is gone can still be in a chat.
        self._shown = {**self._shown, **{model.value: (model.id, model.label) for model in choices.models.values()}}
        return choices

    def shown_model(self, value: str) -> tuple[str, str] | None:
        """Give a model of a chat the id and the label of the report, from memory only.

        Args:
            value: The real value.

        Returns:
            The id and the label. Before the first report, only a value that is one plain name or a name of Skynet
            credit passes. ``None`` leaves the model out.
        """
        known = self._shown.get(value)
        if known is None and capabilities.is_harmless(value, from_catalog=value.startswith("openrouter/")):
            return value, value.rpartition("/")[2]
        return known

    def _report(self, context: CommandContext) -> Result:
        """Answer ``new_chat.capabilities``.

        Args:
            context: The command.

        Returns:
            The report.
        """
        computer = self.services.computer
        return Result(
            Code.OK,
            capabilities.report(
                self.read_choices(context.limits),
                name=computer.name(),
                app_version=computer.app_version,
                limits=computer.limits(context.limits),
            ),
        )

    async def _start(self, context: CommandContext) -> Result:
        """Answer ``new_chat.start``.

        Args:
            context: The command.

        Returns:
            The answer of :func:`start_chat`.
        """
        engine, username = self.services.engine, context.username

        async def start(chat: NewChat) -> None:
            """Start the first turn as the desktop window does.

            Args:
                chat: The start.
            """
            choice = chat.choice
            context.detail.update(mode=choice.mode.value, folder=choice.folder)
            if choice.branch is not None:
                context.detail["branch"] = choice.branch
            await self.services.agent().start(
                RemoteTurn(
                    phone_id=context.phone_id,
                    device=context.device,
                    username=username,
                    conversation_id=chat.chat_id,
                    turn_id=chat.turn_id,
                    new_chat=chat.request_fields(),
                    commit=partial(context.commit, choice.mode.value),
                )
            )

        def check_limits() -> None:
            """Ask the limits again, after each change that runs now."""
            with context.commit(context.body["permission_mode"]):
                pass

        def tell(step: str) -> None:
            """Send the step to each open session of the phone.

            Args:
                step: The step.
            """
            event = {"type": "new_chat.progress", "client_turn_id": context.body["client_turn_id"], "step": step}
            self.services.emit(context.phone_id, [event])

        steps = Steps(
            check_limits=check_limits,
            has_branch=has_branch,
            tell=tell,
            read=lambda: self.read_choices(policy.read_limits(engine, username)),
            is_stored=partial(is_stored, engine, username),
            sync_keys=partial(sync_keys, engine, username),
            start=start,
        )
        return await start_chat(username, context.phone_id, context.body, steps)
