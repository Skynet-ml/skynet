"""Choose, build and pay the machine image of a chat's sandbox (SKY-1406).

The image comes from the chat's environment, else from the ``[run]`` part of
the repository's ``ascent.toml``, else it is Skynet's own machine. The build,
the registry and the ownership checks are the ones of the optimization runs.
"""

from __future__ import annotations

import hashlib
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...billing.budgets import (
    CHAT_IMAGE_KEY_PREFIX,
    BudgetError,
    BudgetInFlightError,
    BudgetInsufficientError,
    BudgetService,
)
from ...billing.operation_pricing import ChargePolicy, OperationQuote
from ...billing.runtime import BudgetRuntime, PaidResult, UsagePendingError
from ...config import settings
from ...sandbox.bridge import metered_copier
from ...sandbox.errors import is_temporary_provider_error
from ...sandbox.image_build import ImageBuildCancelledError, ImageBuilder
from ...sandbox.image_registry import ImageRegistry, image_registry
from ...sandbox.providers.vercel import ImageCopier, ImageCopyError
from ...sandbox.vcr_copy import VcrCopier
from ...storage.models import UserModel
from ...storage.remote import ImageBuildStore
from ...worker.repo_staging import BoxImageError, chat_box_image, image_builder
from ..optimization.blackbox.repo_constraints import ConstraintsError, read_constraints
from ..optimization.blackbox.sandbox_contract import UserImage
from .chat_box_hold import UNPAID_TEXT, BoxHoldError, BoxUnpaidError
from .chat_environment import ChatEnvironment
from .chat_workspace import WorkspaceError

logger = logging.getLogger(__name__)

# A broken image is not built and paid again for each command of the agent.
FAILURE_KEPT_SECONDS = 600.0
_LOCK_WAIT_SECONDS = 1.0
_NO_ACCOUNT = "This account no longer exists, so no image was made."
_LOCKS: WeakValueDictionary[str, _Turn] = WeakValueDictionary()
_LOCKS_GUARD = threading.Lock()


class _Turn:
    """A lock that a weak dictionary can hold."""

    def __init__(self) -> None:
        """Make the lock."""
        self.lock = threading.Lock()


@dataclass(frozen=True)
class BoxImage:
    """The image that a new sandbox starts from."""

    # Names the image in the key of a saved copy.
    reference: str
    # None for Skynet's own machine.
    user: UserImage | None = None
    # What the agent must know about the choice.
    note: str = ""
    # Set for an image of the repository, which a failed start replaces with Skynet's own machine.
    repository_key: str = ""


@contextmanager
def image_start_errors() -> Generator[None]:
    """Turn the failures of an image copy at a sandbox start into errors for the agent.

    Yields:
        Nothing.

    Raises:
        BoxHoldError: When the wallet did not pay the copy.
        WorkspaceError: When the copy failed.
    """
    try:
        yield
    except (BudgetInsufficientError, BudgetInFlightError) as error:
        raise BoxUnpaidError(UNPAID_TEXT) from error
    except (BudgetError, UsagePendingError) as error:
        raise BoxHoldError("The wallet did not answer, so no sandbox opened. Try again later.") from error
    except ImageCopyError as error:
        raise WorkspaceError(str(error)) from error


class _ImageWallet:
    """Pay each image build and copy from the user's wallet, with one closed budget for each."""

    def __init__(self, engine: Any, username: str) -> None:
        """Take nothing from the wallet yet, because a reused image is free.

        Args:
            engine: The SQLAlchemy engine of the wallet.
            username: Who pays.
        """
        self._engine = engine
        self._username = username
        self.cents = 0

    @contextmanager
    def work(self) -> Generator[_ImageWork]:
        """Keep the budgets of paid image work open until the caller stored its result.

        An account deletion refuses while one is open, so no image outlives its account.

        Yields:
            What pays the actions.
        """
        work = _ImageWork(self._engine, self._username)
        try:
            yield work
        finally:
            self.cents += work.close()

    def execute(self, *args: Any, **options: Any) -> Any:
        """Reserve, run and settle one paid action whose result needs no record.

        Args:
            *args: The quote, the policy and the action, as :meth:`BudgetRuntime.execute` takes them.
            **options: Its other arguments.

        Returns:
            The action's result.

        Raises:
            BudgetError: When the wallet cannot pay, so the action did not start.
            WorkspaceError: When the account no longer exists, so the action did not start.
        """
        with self.work() as work:
            return work.execute(*args, **options)


class _ImageWork:
    """The paid actions that end in one stored image."""

    def __init__(self, engine: Any, username: str) -> None:
        """Open no budget yet.

        Args:
            engine: The SQLAlchemy engine of the wallet.
            username: Who pays.
        """
        self._service = BudgetService(engine=engine)
        self._engine = engine
        self._username = username
        self._budgets: list[str] = []

    def _account_exists(self) -> bool:
        """Look for the user's account, and wait for a deletion that runs now.

        Returns:
            False after its deletion.
        """
        with Session(self._engine) as session:
            row = select(UserModel.email).where(UserModel.email == self._username).with_for_update(read=True)
            return session.scalar(row) is not None

    def execute(
        self, quote: OperationQuote, policy: ChargePolicy, dispatch: Callable[[], PaidResult[Any]], **options: Any
    ) -> Any:
        """Reserve, run and settle one paid action.

        Args:
            quote: The highest cost.
            policy: How the cost becomes a charge.
            dispatch: The action.
            **options: The other arguments of :meth:`BudgetRuntime.execute`.

        Returns:
            The action's result.

        Raises:
            BudgetError: When the wallet cannot pay, so the action did not start.
            WorkspaceError: When the account no longer exists, so the action did not start.
        """
        # A budget for a deleted account could open a new wallet for it.
        if not self._account_exists():
            raise WorkspaceError(_NO_ACCOUNT)
        budget = self._service.create(
            self._username, 1, idempotency_key=f"{CHAT_IMAGE_KEY_PREFIX}{uuid4().hex}", uncapped=True
        )
        self._budgets.append(budget.id)
        runtime = BudgetRuntime(
            self._service,
            username=self._username,
            budget_id=budget.id,
            generation=budget.generation,
            phase="setup",
            wait_timeout=10.0,
        )
        gone = False

        def run() -> PaidResult[Any]:
            """Run the action for an account that still exists.

            Returns:
                The action's result, or a refusal that charges nothing.
            """
            nonlocal gone
            # From here an open budget stops the deletion; one that committed before the budget shows here.
            gone = not self._account_exists()
            if gone:
                return PaidResult(value=None, provider_usd=None, evidence={"account": "deleted"}, refused=True)
            return dispatch()

        value = runtime.execute(quote, policy, run, **options)
        if gone:
            raise WorkspaceError(_NO_ACCOUNT)
        return value

    def close(self) -> int:
        """Close the budgets of the finished actions.

        Returns:
            The whole cents that they took.
        """
        cents = 0
        for budget_id in self._budgets:
            try:
                cents += self._service.stop_admission(budget_id, self._username, reason="image_done").billed_cents
            except Exception as error:
                # The charge is settled, and after some hours an open budget no longer stops an account deletion.
                logger.warning("The budget of a chat image did not close: %s", type(error).__name__)
        return cents


def _vercel_copier() -> ImageCopier | None:
    """Return the copier that brings a user image to the sandbox provider.

    Returns:
        The copier, or None when this server has no provider account.
    """
    if not (settings.vercel_token and settings.vercel_team_id and settings.vercel_project_id):
        return None
    return VcrCopier(settings.vercel_token.get_secret_value(), settings.vercel_team_id, settings.vercel_project_id)


class ChatBoxImages:
    """Resolve the images of one user's chat sandboxes, and build each only once."""

    def __init__(
        self,
        engine: Any,
        username: str,
        default: str,
        *,
        builder: Callable[[], ImageBuilder | None] = image_builder,
        registry: Callable[[], ImageRegistry | None] = image_registry,
        copier: Callable[[], ImageCopier | None] = _vercel_copier,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Use the deployment's builder and registry.

        Args:
            engine: The engine of the image builds and the wallet.
            username: The owner, who pays.
            default: The image of Skynet's own machine.
            builder: Returns the image builder of the runs.
            registry: Returns the user image registry.
            copier: Returns the copier to the sandbox provider.
            clock: The monotonic time.
        """
        self._username = username
        self._default = BoxImage(default)
        self._builder = builder
        self._registry = registry
        self._copier = copier
        self._clock = clock
        self._store = ImageBuildStore(engine)
        self._wallet = _ImageWallet(engine, username)
        self._failed: dict[str, tuple[float, str]] = {}

    def resolve(self, environment: ChatEnvironment, archive: bytes | None, stopped: threading.Event) -> BoxImage:
        """Return the image of the next sandbox, and build it when no earlier build has the same inputs.

        Args:
            environment: The chat's environment.
            archive: The packed repository of the chat, or None.
            stopped: Set when nobody waits for the sandbox any more.

        Returns:
            The image. An image of the repository that does not work gives Skynet's own machine with a note, so
            the agent can correct the file.

        Raises:
            WorkspaceError: When the environment's own image does not work, or nobody waits.
            BoxHoldError: When the wallet cannot pay the build.
        """
        if environment.image:
            return self._own(environment.image, "image", None, stopped)
        if environment.dockerfile:
            return self._own(environment.dockerfile, "environment", None, stopped)
        if archive is None:
            return self._default
        with tempfile.TemporaryDirectory(prefix="chat-repo-") as folder:
            packed = Path(folder) / "repository.tgz"
            packed.write_bytes(archive)
            try:
                constraints = read_constraints(packed, require_version=False)
            except ConstraintsError as error:
                # The file possibly names no image at all, so the note says only what is true for each such file.
                return BoxImage(
                    self._default.reference,
                    note="Note: the repository's ascent.toml is not valid, so this sandbox is Skynet's own machine. "
                    f"{str(error)[-4000:]}\n",
                )
            role = constraints.run_role if constraints is not None else None
            if role is None or not (role.image or role.dockerfile):
                return self._default
            source, value = ("image", role.image) if role.image else ("dockerfile", role.dockerfile)
            key = _key(source, str(value), archive)
            try:
                return BoxImage(**self._image(source, str(value), packed, key, stopped), repository_key=key)
            except BoxImageError as error:
                return self._fallback(str(error))

    def _own(self, value: str, source: str, archive: Path | None, stopped: threading.Event) -> BoxImage:
        """Return the image that the user set on the environment.

        Args:
            value: The reference or the Dockerfile text.
            source: The kind of ``value``.
            archive: The build context, or None.
            stopped: Set when nobody waits any more.

        Returns:
            The image.

        Raises:
            WorkspaceError: When the image does not work.
        """
        try:
            return BoxImage(**self._image(source, value, archive, _key(source, value, b""), stopped))
        except BoxImageError as error:
            raise WorkspaceError(
                "The image of this chat's environment does not work, so no sandbox opened. Tell the user to correct "
                f"it in the environment's settings. {str(error)[-4000:]}"
            ) from error

    def _fallback(self, reason: str) -> BoxImage:
        """Return Skynet's own machine with the reason why the repository's image is not used.

        Args:
            reason: What failed.

        Returns:
            The image with its note.
        """
        note = (
            "Note: this sandbox does not use the image of the repository's ascent.toml, because it does not work. "
            f"It counts again in a new chat after a correction is in the branch. {reason[-4000:]}\n"
        )
        return BoxImage(self._default.reference, note=note)

    def _image(
        self, source: str, value: str, archive: Path | None, key: str, stopped: threading.Event
    ) -> dict[str, Any]:
        """Get one user image, one at a time for each user, so two chats do not pay the same build twice.

        Args:
            source: The kind of ``value``.
            value: The reference, path or text.
            archive: The build context, or None.
            key: Names these inputs.
            stopped: Set when nobody waits any more.

        Returns:
            The first fields of the :class:`BoxImage`.

        Raises:
            BoxImageError: When the image does not work.
            WorkspaceError: When nobody waits, or the wallet cannot pay.
        """
        failed = self._failed.get(key)
        if failed is not None and self._clock() - failed[0] < FAILURE_KEPT_SECONDS:
            raise BoxImageError(failed[1])
        with _LOCKS_GUARD:
            turn = _LOCKS.get(self._username)
            if turn is None:
                turn = _LOCKS[self._username] = _Turn()
        while not turn.lock.acquire(timeout=_LOCK_WAIT_SECONDS):
            if stopped.is_set():
                raise WorkspaceError("This chat closed while its image was prepared.")
        try:
            with image_start_errors(), self._wallet.work() as work:
                image = chat_box_image(
                    archive,
                    source,
                    value,
                    owner_id=f"chat:{uuid4().hex}",
                    username=self._username,
                    builder=self._builder(),
                    store=self._store,
                    budget=work,
                    registry=self._registry(),
                    copies=True,
                    cancelled=stopped.is_set,
                )
        except ImageBuildCancelledError as error:
            raise WorkspaceError("This chat closed while its image was built.") from error
        except BoxImageError as error:
            self._failed[key] = (self._clock(), str(error))
            raise
        finally:
            turn.lock.release()
        return {"reference": image.reference, "user": image}

    def options(self, image: BoxImage) -> dict[str, Any]:
        """Return the provider options that start a sandbox from a user image.

        Args:
            image: The resolved image.

        Returns:
            The options; none for Skynet's own machine.

        Raises:
            WorkspaceError: When the registry gave no access, or this server cannot copy an image.
        """
        user = image.user
        if user is None:
            return {}
        copier = self._copier()
        if copier is None:
            raise WorkspaceError("This server cannot start a sandbox from your own image.")
        try:
            credentials = user.credentials() if user.credentials is not None else None
        except Exception as error:
            # Only the type: a registry message can echo a token.
            raise WorkspaceError(f"The registry of the chat's image did not answer: {type(error).__name__}.") from None
        return {
            "pull_credentials": credentials,
            "source_image": user.reference,
            "user_image_repository": user.repository,
            "copy_image": metered_copier(copier, self._wallet),
        }

    def start_failed(self, image: BoxImage, error: Exception) -> None:
        """Use Skynet's own machine next time when no sandbox starts from the repository's image.

        Args:
            image: The image of the failed start.
            error: The failure.
        """
        if image.repository_key and not isinstance(error, BoxHoldError) and not is_temporary_provider_error(error):
            reason = str(error) if isinstance(error, WorkspaceError) else type(error).__name__
            self._failed[image.repository_key] = (self._clock(), f"No sandbox started from it: {reason}")

    def take_cents(self) -> int:
        """Take the whole cents that builds and copies took from the wallet since the last call.

        Returns:
            The cents.
        """
        cents, self._wallet.cents = self._wallet.cents, 0
        return cents


def _key(source: str, value: str, archive: bytes) -> str:
    """Name the inputs of an image.

    Args:
        source: The kind of ``value``.
        value: The reference, path or text.
        archive: The packed repository, or nothing.

    Returns:
        A hash.
    """
    digest = hashlib.sha256(f"{source}\0{len(value)}\0{value}\0".encode())
    digest.update(archive)
    return digest.hexdigest()
